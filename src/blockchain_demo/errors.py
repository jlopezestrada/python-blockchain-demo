"""Exception hierarchy shared by the whole package.

Everything the package raises on purpose derives from :class:`BlockchainError`,
so an application can catch that single type at its boundary (the CLI and the
HTTP API do exactly this) and still let genuine bugs surface as other errors.
"""


class BlockchainError(Exception):
    """Base class of every error raised on purpose by this package."""


class ConfigError(BlockchainError):
    """The chain configuration is inconsistent."""


class SerializationError(BlockchainError):
    """Data received from outside does not have the expected shape."""


class InvalidTransactionError(BlockchainError):
    """A transaction breaks a rule of the protocol."""


class InvalidBlockError(BlockchainError):
    """A block breaks a rule of the protocol.

    Attributes:
        code: Short machine-readable reason, such as ``"bad_proof"``.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class UnknownParentError(InvalidBlockError):
    """The block may be fine, but the block it builds on is not known yet."""

    def __init__(self, message: str) -> None:
        super().__init__("unknown_parent", message)


class MiningError(BlockchainError):
    """A block could not be produced."""


class ContractError(BlockchainError):
    """Contract code is malformed, or a contract does not exist."""


class AssemblerError(ContractError):
    """Contract source code could not be assembled.

    Attributes:
        line: 1-based line number of the problem, or 0 when it has no line.
    """

    def __init__(self, message: str, line: int = 0) -> None:
        super().__init__(f"line {line}: {message}" if line else message)
        self.line = line


class WalletError(BlockchainError):
    """A wallet could not be created, opened or used."""


class StorageError(BlockchainError):
    """The chain could not be read from or written to disk."""


class NetworkError(BlockchainError):
    """A peer could not be reached or answered with something unusable."""


class UnreachableError(NetworkError):
    """A peer did not answer. It may do so later."""
