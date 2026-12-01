"""Typed errors raised by kt-agy, all under KohakuTerrarium's ``KTError``."""

from kohakuterrarium.errors import KTError

SIGN_IN_HINT = (
    "Sign in to Antigravity yourself: run `agy acp --login` in a terminal. "
    "kt-agy never handles credentials."
)


class AgyError(KTError, RuntimeError):
    """Base class for every kt-agy failure."""


class AgyNotFoundError(AgyError, FileNotFoundError):
    """The ``agy`` binary could not be located."""


class AgyVersionError(AgyError):
    """The installed ``agy`` is older than kt-agy supports."""


class AgyProcessError(AgyError):
    """The ``agy acp`` process failed to start or exited unexpectedly."""

    def __init__(self, message: str, stderr_tail: str = ""):
        super().__init__(message if not stderr_tail else f"{message}\n{stderr_tail}")
        self.stderr_tail = stderr_tail


class AcpConnectionClosed(AgyError, ConnectionError):
    """The ACP stream ended while requests were still waiting for answers."""


class AcpRpcError(AgyError):
    """A JSON-RPC error answer from ``agy acp``."""

    def __init__(self, code: int, message: str, data: object = None):
        super().__init__(f"ACP error {code}: {message}")
        self.code = code
        self.rpc_message = message
        self.data = data


class AcpAuthRequired(AcpRpcError):
    """``agy acp`` answered ``Authentication required`` (code -32000)."""

    def __init__(self, message: str, data: object = None):
        super().__init__(-32000, message, data)

    def __str__(self) -> str:
        return f"Antigravity is not signed in ({self.rpc_message}). {SIGN_IN_HINT}"


class AcpProtocolError(AgyError):
    """``agy acp`` violated the protocol kt-agy expects (bad version, bad shape)."""


class AcpCapabilityError(AgyError, ValueError):
    """Prompt content the running ``agy`` said it does not accept."""


class BridgeError(AgyError):
    """A failure on the local channel between agy-launched helpers and KT."""


class BridgeAuthError(BridgeError, PermissionError):
    """A channel peer presented a wrong or missing token."""


def rpc_error(code: int, message: str, data: object = None) -> AcpRpcError:
    """The typed exception for a JSON-RPC error answer."""
    if code == -32000 and "auth" in message.lower():
        return AcpAuthRequired(message, data)
    return AcpRpcError(code, message, data)
