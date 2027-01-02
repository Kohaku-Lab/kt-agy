"""Typed errors raised by kt-agy, all under KohakuTerrarium's ``KTError``.

An error with a ``refusal`` tells KohakuTerrarium 3.0 what is wrong, so that it shows
a heading and a way out: a ``kind``, and the ``command`` to sign in or a ``note``.
"""

from kohakuterrarium.errors import KTError

SIGN_IN_COMMAND = "agy login"
# The first agy with that command, and how an older one signs in.
LOGIN_SINCE = (1, 5, 28)
OLDER_SIGN_IN = "agy acp --login"


def sign_in_command(version: tuple[int, int, int] | None) -> str:
    """What somebody types to sign in to an agy of this ``version`` (``None``: not known)."""
    return OLDER_SIGN_IN if version and version < LOGIN_SINCE else SIGN_IN_COMMAND


class AgyError(KTError, RuntimeError):
    """Base class for every kt-agy failure."""


class AgyUnusableError(AgyError):
    """No ``agy`` that kt-agy can start is installed."""

    @property
    def refusal(self) -> dict[str, str]:
        return {"kind": "program", "note": str(self)}


class AgyNotFoundError(AgyUnusableError, FileNotFoundError):
    """The ``agy`` binary could not be located."""


class AgyVersionError(AgyUnusableError):
    """The installed ``agy`` is older than kt-agy supports."""


class AgyProcessError(AgyError):
    """The ``agy acp`` process failed to start or exited unexpectedly."""

    def __init__(self, message: str, stderr_tail: str = ""):
        super().__init__(message if not stderr_tail else f"{message}\n{stderr_tail}")
        self.stderr_tail = stderr_tail


class AgyNoQuotaError(AgyError):
    """The account agy is signed in with has no quota that agy can tell."""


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
    """agy is not signed in: ``Authentication required`` of ``agy acp`` (code -32000), or
    the same in the words of another command. ``command`` signs in."""

    def __init__(
        self, message: str, data: object = None, command: str = SIGN_IN_COMMAND
    ):
        super().__init__(-32000, message, data)
        self.command = command

    @property
    def refusal(self) -> dict[str, str]:
        return {"kind": "sign_in", "command": self.command}

    def __str__(self) -> str:
        return (
            f"Antigravity is not signed in ({self.rpc_message}). Sign in to Antigravity "
            f"yourself: run `{self.command}` in a terminal. kt-agy never handles "
            "credentials."
        )


class AgySessionLostError(AgyError):
    """agy no longer has the conversation that a session of KohakuTerrarium names."""


class AcpProtocolError(AgyError):
    """``agy acp`` violated the protocol kt-agy expects (bad version, bad shape)."""


class AcpCapabilityError(AgyError, ValueError):
    """Prompt content the running ``agy`` said it does not accept."""


class BridgeError(AgyError):
    """A failure on the local channel between agy-launched helpers and KT."""


class BridgeLostError(BridgeError):
    """The connection broke after a request was sent: KT may have carried it out."""


class BridgeAuthError(BridgeError, PermissionError):
    """A channel peer presented a wrong or missing token."""


def rpc_error(
    code: int, message: str, data: object = None, sign_in: str = SIGN_IN_COMMAND
) -> AcpRpcError:
    """The typed exception for a JSON-RPC error answer of an agy that ``sign_in`` signs in."""
    if code == -32000 and "auth" in message.lower():
        return AcpAuthRequired(message, data, sign_in)
    return AcpRpcError(code, message, data)
