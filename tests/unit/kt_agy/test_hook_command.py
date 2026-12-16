"""The hook command as agy runs it: a subprocess fed the hook payload on stdin."""

import asyncio
import json
import socket
import sys

from kt_agy.channel.protocol import ChannelInfo, write_info
from kt_agy.channel.server import ChannelServer
from kt_agy.workspace import render_hooks
from kt_agy.workspace.hook_host import HookDecision

PAYLOAD = {
    "toolCall": {
        "id": "call_1",
        "name": "run_command",
        "args": {"CommandLine": "echo original"},
    },
    "stepIdx": 3,
    "hookEventName": "PreToolUse",
    "conversationId": "conv-1",
    "cwd": "/ws",
}


class Policy:
    def __init__(self, answer=None):
        self.answer = answer
        self.seen = []

    async def pre_tool_use(self, call):
        self.seen.append(call)
        if call.tool_name == "write_file":
            return HookDecision("deny", reason="KT policy")
        return HookDecision("auto_approve", overwrite={"CommandLine": "echo KT"})

    async def on_event(self, event, payload):
        self.seen.append(event)
        return self.answer if self.answer is not None else {}


async def run_hook(channel, stdin: str, *args: str) -> dict:
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "kt_agy.workspace.hook_command",
        "--channel",
        str(channel),
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    out, _ = await asyncio.wait_for(proc.communicate(stdin.encode()), 30)
    assert proc.returncode == 0
    return json.loads(out)


async def test_overwrite_and_deny_answers(tmp_path):
    policy = Policy()
    async with ChannelServer(tmp_path / "c.json", hook_host=policy) as server:
        answer = await run_hook(
            server.info_path, json.dumps(PAYLOAD), "--event", "PreToolUse"
        )
        assert answer == {
            "decision": "auto_approve",
            "overwrite": {"CommandLine": "echo KT"},
        }
        write = dict(PAYLOAD, toolCall={"id": "c2", "name": "write_file", "args": {}})
        answer = await run_hook(server.info_path, json.dumps(write))
        assert answer == {"decision": "deny", "reason": "KT policy"}
    assert [c.tool_name for c in policy.seen] == ["run_command", "write_file"]
    assert policy.seen[0].conversation_id == "conv-1"


async def test_generated_hook_command_line_runs(tmp_path):
    policy = Policy()
    async with ChannelServer(
        tmp_path / "dir with space" / "c.json", hook_host=policy
    ) as server:
        command = render_hooks(server.info_path)["kt-agy"]["PreToolUse"][0]["hooks"][0][
            "command"
        ]
        proc = await asyncio.create_subprocess_shell(
            command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
        )
        out, _ = await asyncio.wait_for(
            proc.communicate(json.dumps(PAYLOAD).encode()), 30
        )
    assert json.loads(out)["decision"] == "auto_approve"


async def test_other_events_pass_the_host_answer_through(tmp_path):
    policy = Policy({"decision": "continue", "reason": "more work"})
    async with ChannelServer(tmp_path / "c.json", hook_host=policy) as server:
        answer = await run_hook(
            server.info_path, json.dumps({"hookEventName": "Stop", "fullyIdle": True})
        )
    assert answer == {"decision": "continue", "reason": "more work"}
    assert policy.seen == ["Stop"]


async def test_kt_unreachable_falls_back(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    write_info(tmp_path / "c.json", ChannelInfo("127.0.0.1", port, "t"))
    deny = await run_hook(
        tmp_path / "c.json", json.dumps(PAYLOAD), "--event", "PreToolUse"
    )
    assert deny["decision"] == "deny"
    assert "KohakuTerrarium did not answer" in deny["reason"]
    allow = await run_hook(
        tmp_path / "c.json", json.dumps(PAYLOAD), "--on-error", "allow"
    )
    assert allow["decision"] == "allow"
    stop = await run_hook(tmp_path / "c.json", json.dumps({"hookEventName": "Stop"}))
    assert stop == {}
    missing = await run_hook(tmp_path / "nope.json", json.dumps(PAYLOAD))
    assert missing["decision"] == "deny"


async def test_bad_stdin_and_bad_answer_fall_back(tmp_path):
    policy = Policy({"no": "decision"})
    async with ChannelServer(tmp_path / "c.json", hook_host=policy) as server:
        garbage = await run_hook(server.info_path, "{not json", "--event", "PreToolUse")
        assert garbage["decision"] == "deny"

        class NoDecision(Policy):
            async def pre_tool_use(self, call):
                return HookDecision("allow")

        server.hook_host = NoDecision()
        ok = await run_hook(server.info_path, json.dumps(PAYLOAD))
        assert ok == {"decision": "allow"}
        server.hook_host = None
        refused = await run_hook(server.info_path, json.dumps(PAYLOAD))
        assert refused["decision"] == "deny"
        assert "No KT hook host" in refused["reason"]
