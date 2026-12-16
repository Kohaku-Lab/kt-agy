"""Wire format and connection file of the local KT channel.

Helpers that agy launches (the MCP bridge, the hook command) reach the KT
process over loopback TCP. The KT side writes ``{host, port, token}`` to a
connection file readable only by the user; a peer's first line must carry
that token. After that, each line is one JSON request or answer.

Stdlib only: the hook command imports this on every tool call.
"""

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kt_agy.errors import BridgeError

CHANNEL_ENV = "KT_AGY_CHANNEL"
CONNECT_TIMEOUT = 10.0
AUTH_TIMEOUT = 10.0
LINE_LIMIT = 64 * 1024 * 1024

ROLE_BRIDGE = "bridge"
ROLE_HOOK = "hook"

METHOD_TOOLS_LIST = "tools/list"
METHOD_TOOLS_CALL = "tools/call"
METHOD_HOOK = "hook/event"
METHOD_CANCEL = "$/cancel"


@dataclass(frozen=True)
class ChannelInfo:
    host: str
    port: int
    token: str

    def to_json(self) -> str:
        return json.dumps({"host": self.host, "port": self.port, "token": self.token})


def write_info(path: Path, info: ChannelInfo) -> None:
    """Write the connection file with owner-only permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(tmp, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(info.to_json())
    if sys.platform != "win32":
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def read_info(path: Path) -> ChannelInfo:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return ChannelInfo(str(data["host"]), int(data["port"]), str(data["token"]))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise BridgeError(f"Cannot read the KT channel file {path}: {exc}") from exc


def channel_path(explicit: str | None) -> Path:
    """The connection file from ``--channel`` or ``$KT_AGY_CHANNEL``."""
    value = explicit or os.environ.get(CHANNEL_ENV)
    if not value:
        raise BridgeError(f"No KT channel given (--channel or ${CHANNEL_ENV})")
    return Path(value)


def encode(message: dict[str, Any]) -> bytes:
    return (
        json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    )


def decode(line: bytes) -> dict[str, Any]:
    message = json.loads(line)
    if not isinstance(message, dict):
        raise ValueError("channel message is not an object")
    return message
