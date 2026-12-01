"""The command agy runs for each hook event; it asks KT over the channel.

Reads the hook payload from stdin, forwards it to the KT hook host and writes
the answer to stdout as agy's hook contract expects. When KT cannot answer,
``PreToolUse`` falls back to ``--on-error`` (default ``deny``) and every other
event answers ``{}``.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from kt_agy.channel.client import ChannelClient
from kt_agy.channel.protocol import METHOD_HOOK, ROLE_HOOK, channel_path
from kt_agy.errors import BridgeError

ASK_TIMEOUT = 3600.0


async def ask(path: Path, event: str, payload: dict[str, Any]) -> dict[str, Any]:
    client = await ChannelClient.connect_file(path, ROLE_HOOK)
    try:
        result = await asyncio.wait_for(
            client.request(METHOD_HOOK, {"event": event, "payload": payload}),
            ASK_TIMEOUT,
        )
    finally:
        await client.close()
    if not isinstance(result, dict):
        raise BridgeError(f"KT answered a non-object for {event}")
    return result


def fallback(event: str, on_error: str, error: BaseException) -> dict[str, Any]:
    if event != "PreToolUse":
        return {}
    return {
        "decision": on_error,
        "reason": f"KohakuTerrarium did not answer this hook: {error}",
    }


def answer(channel: str | None, event: str, on_error: str, raw: str) -> dict[str, Any]:
    """The hook's stdout object for ``raw`` stdin."""
    try:
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            raise ValueError("hook payload is not a JSON object")
        event = event or str(payload.get("hookEventName", ""))
        result = asyncio.run(ask(channel_path(channel), event, payload))
    except (BridgeError, OSError, ValueError, asyncio.TimeoutError) as exc:
        return fallback(event, on_error, exc)
    if event == "PreToolUse" and not isinstance(result.get("decision"), str):
        return fallback(event, on_error, BridgeError("answer has no decision"))
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kt-agy-hook")
    parser.add_argument("--channel", help="KT channel connection file")
    parser.add_argument("--event", default="", help="hook event name")
    parser.add_argument("--on-error", default="deny", choices=("allow", "deny", "ask"))
    args = parser.parse_args(argv)
    result = answer(args.channel, args.event, args.on_error, sys.stdin.read())
    sys.stdout.write(json.dumps(result))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
