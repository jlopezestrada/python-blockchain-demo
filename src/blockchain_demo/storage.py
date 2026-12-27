"""Storage: keeping the chain on disk.

The file is an append-only log with one JSON document per line: first the chain
configuration, then every accepted block in the order in which it arrived. Nothing
is ever rewritten, like in the ledger itself, and a text editor is enough to look
inside.

There is no need to trust the file either. Loading it runs every block through the
same validation as a block that comes from a stranger.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from types import TracebackType
from typing import IO, Any

from blockchain_demo.block import Block
from blockchain_demo.config import ChainConfig
from blockchain_demo.errors import BlockchainError, StorageError
from blockchain_demo.utils import canonical_json, parse_json

logger = logging.getLogger(__name__)

FORMAT = 1

_FIRST_BYTES = b'{"config":{'
"""How every chain file starts. Tells an unfinished one from a file of somebody else."""


class BlockStore:
    """The block log of one chain.

    The store holds a lock while it is open, so two programs cannot write to the
    same chain at once. Use it as a context manager or call :meth:`close`.

    Args:
        path: The file. It is created when the first configuration is known.

    Raises:
        StorageError: If the file is in use or cannot be opened.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._lock_file: IO[bytes] = path.with_name(path.name + ".lock").open("a+b")
        except OSError as error:
            raise StorageError(f"{path} cannot be opened: {error}") from error
        try:
            _lock(self._lock_file)
        except OSError as error:
            self._lock_file.close()
            raise StorageError(f"{path} is in use by another process ({error})") from error
        try:
            self._file: IO[bytes] = path.open("a+b")
        except OSError as error:
            self._lock_file.close()
            raise StorageError(f"{path} cannot be opened: {error}") from error

    def __enter__(self) -> BlockStore:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Release the file."""
        self._file.close()
        self._lock_file.close()

    def read_config(self) -> ChainConfig | None:
        """Return the configuration of the stored chain, or ``None`` if it is new.

        Raises:
            StorageError: If the file is something else.
        """
        self._file.seek(0)
        line = self._file.readline()
        if not line.endswith(b"\n"):
            # Either empty, or killed while writing the first line. The file will be
            # started again, so make sure that it is not a document of the user.
            if line[: len(_FIRST_BYTES)] != _FIRST_BYTES[: len(line)]:
                raise StorageError(f"{self.path} is not a chain file")
            return None
        try:
            raw = parse_json(line)
            if not isinstance(raw, dict) or raw.get("format") != FORMAT:
                raise StorageError(f"{self.path} is not a chain file of this version")
            return ChainConfig.from_dict(raw.get("config"))
        except StorageError:
            raise
        except BlockchainError as error:
            raise StorageError(
                f"{self.path} does not start with a chain configuration: {error}"
            ) from error

    def load(self, config: ChainConfig) -> Iterator[Block]:
        """Yield the stored blocks, or start the log if it is empty.

        If the program was killed while it wrote the last line, that incomplete
        line is removed. Any other damage is an error.

        Raises:
            StorageError: If the file is damaged or belongs to another chain.
        """
        stored = self.read_config()
        if stored is None:
            self._file.truncate(0)
            self._write({"format": FORMAT, "config": config.to_dict()})
            return
        if stored != config:
            raise StorageError(f"{self.path} has a chain with another configuration")
        while True:
            start = self._file.tell()
            line = self._file.readline()
            if not line:
                return
            if not line.endswith(b"\n"):
                logger.warning("Removing an incomplete block at the end of %s", self.path)
                self._file.truncate(start)
                return
            try:
                block = Block.from_dict(parse_json(line))
            except BlockchainError as error:
                raise StorageError(f"{self.path} is damaged at byte {start}: {error}") from error
            yield block

    def append(self, block: Block) -> None:
        """Write a block and make sure that it reaches the disk."""
        self._write(block.to_dict())

    def _write(self, document: dict[str, Any]) -> None:
        try:
            self._file.write(canonical_json(document) + b"\n")
            self._file.flush()
            os.fsync(self._file.fileno())
        except OSError as error:
            raise StorageError(f"{self.path} cannot be written: {error}") from error


def _lock(file: IO[bytes]) -> None:
    """Lock a file until it is closed. Raises OSError if somebody else has the lock."""
    if sys.platform == "win32":
        import msvcrt

        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
