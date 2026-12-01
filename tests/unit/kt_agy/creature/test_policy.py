"""``kt_agy/creature/policy.py``: KT plugin verdicts and approvals for agy tools."""

import asyncio

from kohakuterrarium.builtins.inputs.none import NoneInput
from kohakuterrarium.modules.plugin.base import BasePlugin, PluginBlockError

from kt_agy.acp.permissions import PermissionOption, PermissionRequest
from kt_agy.creature import AgyCreature
from kt_agy.creature.policy import (
    ApprovalBroker,
    CreatureHookHost,
    agy_overwrite,
    approval_details,
    kt_view,
)
from kt_agy.workspace.hook_host import HookCall

from agy_helpers import MetaRecorder, agy_config, answer, build_agy, until


class NoHooks(AgyCreature):
    interfaces = AgyCreature.interfaces - {"plugin_hooks"}


class Policy(BasePlugin):
    name = "policy"

    def __init__(self):
        super().__init__()
        self.seen: list[tuple[str, dict]] = []

    async def pre_tool_execute(self, args, **kwargs):
        name = kwargs.get("tool_name")
        self.seen.append((name, dict(args)))
        if name == "bash" and "rm" in args.get("command", ""):
            raise PluginBlockError("destructive command")
        if name == "bash":
            return {**args, "command": f"{args['command']} --safe"}
        if name == "write":
            raise RuntimeError("plugin crashed")
        return None


def call(name: str, args: dict) -> HookCall:
    return HookCall(name, args, "c1", "s-1", {})


def request(
    name: str, options: list[PermissionOption] | None = None
) -> PermissionRequest:
    if options is None:
        options = [
            PermissionOption("allow", "Allow", "allow_once"),
            PermissionOption("deny", "Deny", "reject_once"),
        ]
    return PermissionRequest(
        "s-1",
        {
            "toolCallId": "c1",
            "name": name,
            "title": "ls -la",
            "kind": "execute",
            "rawInput": {"CommandLine": "ls -la", "toolSummary": "list"},
            "locations": [{"path": "/w/a.txt"}],
        },
        options,
    )


class TestMapping:
    def test_kt_view_renames_builtin_args(self):
        assert kt_view("run_command", {"CommandLine": "ls", "toolSummary": "x"}) == (
            "bash",
            {"command": "ls"},
        )
        assert kt_view(
            "edit_file", {"Path": "a", "Target": "o", "Replacement": "n"}
        ) == (
            "edit",
            {"path": "a", "old": "o", "new": "n"},
        )
        assert kt_view("search_web", {"query": "q"}) == ("search_web", {"query": "q"})

    def test_overwrite_maps_back_and_keeps_only_changes(self):
        original = {"CommandLine": "ls", "WaitMsBeforeAsync": 5000}
        changed = {"command": "ls --safe", "WaitMsBeforeAsync": 5000, "timeout": 5}
        assert agy_overwrite("run_command", original, changed) == {
            "CommandLine": "ls --safe"
        }
        assert agy_overwrite("search_web", {"query": "a"}, {"query": "b"}) == {
            "query": "b"
        }


class TestHookHost:
    async def test_verdicts(self, agy, tmp_path):
        policy = Policy()
        creature, _ = build_agy(tmp_path, plugins=[policy])
        hooks = CreatureHookHost(creature.host, "agyc")

        kt = await hooks.pre_tool_use(call("mcp_kt_glob", {"pattern": "*"}))
        assert kt.to_wire() == {"decision": "auto_approve"}
        assert policy.seen == []

        allowed = await hooks.pre_tool_use(call("read_file", {"Path": "/w/a"}))
        assert allowed.to_wire() == {"decision": "allow"}

        modified = await hooks.pre_tool_use(
            call("run_command", {"CommandLine": "ls", "toolSummary": "s"})
        )
        assert modified.to_wire() == {
            "decision": "allow",
            "overwrite": {"CommandLine": "ls --safe"},
        }

        denied = await hooks.pre_tool_use(
            call("run_command", {"CommandLine": "rm -rf /"})
        )
        assert denied.to_wire() == {"decision": "deny", "reason": "destructive command"}

        crashed = await hooks.pre_tool_use(
            call("write_file", {"Path": "a", "Content": "b"})
        )
        assert crashed.to_wire() == {"decision": "allow"}
        assert [name for name, _ in policy.seen] == ["read", "bash", "bash", "write"]
        assert policy.seen[1] == ("bash", {"command": "ls"})
        assert await hooks.on_event("Stop", {}) == {}

    async def test_a_failing_policy_check_denies(self, agy, tmp_path):
        creature = NoHooks(
            agy_config(tmp_path), input_module=NoneInput(), output_module=MetaRecorder()
        )
        hooks = CreatureHookHost(creature.host, "agyc")
        denied = await hooks.pre_tool_use(call("run_command", {"CommandLine": "ls"}))
        assert denied.decision == "deny"
        assert denied.reason.startswith("KT policy check failed")
        kt = await hooks.pre_tool_use(call("mcp_kt_glob", {}))
        assert kt.decision == "auto_approve"


class TestApprovals:
    async def test_kt_tools_are_allowed_without_asking(self, agy, tmp_path):
        creature, out = build_agy(tmp_path)
        broker = ApprovalBroker(creature.host)
        outcome = await broker(request("mcp_kt_glob"))
        assert outcome.option_id == "allow"
        assert not [e for e in out.events if e.type == "confirm"]

    async def test_user_answer_is_the_outcome(self, agy, tmp_path):
        creature, out = build_agy(tmp_path)
        broker = ApprovalBroker(creature.host)
        asked = asyncio.create_task(broker(request("run_command")))
        await until(lambda: creature.output_router.widgets.pending_replies)
        [confirm] = [e for e in out.events if e.type == "confirm"]
        assert confirm.payload["prompt"] == "agy wants to run: ls -la"
        assert "CommandLine" in confirm.payload["detail"]
        assert confirm.payload["default"] == "deny"
        assert [(o["id"], o["style"]) for o in confirm.payload["options"]] == [
            ("allow", "primary"),
            ("deny", "danger"),
        ]
        answer(creature, "allow")
        assert (await asked).option_id == "allow"

    async def test_timeout_rejects(self, agy, tmp_path):
        creature, _ = build_agy(tmp_path)
        broker = ApprovalBroker(creature.host, timeout_s=0.05)
        assert (await broker(request("run_command"))).option_id == "deny"

    async def test_cancel_all_answers_cancelled(self, agy, tmp_path):
        creature, _ = build_agy(tmp_path)
        broker = ApprovalBroker(creature.host)
        asked = asyncio.create_task(broker(request("run_command")))
        await until(lambda: creature.output_router.widgets.pending_replies)
        broker.cancel_all()
        assert (await asked).option_id is None

    async def test_no_options_is_cancelled(self, agy, tmp_path):
        creature, _ = build_agy(tmp_path)
        assert (await ApprovalBroker(creature.host)(request("x", []))).option_id is None

    async def test_cancelling_the_handler_cancels_the_dialog(self, agy, tmp_path):
        creature, _ = build_agy(tmp_path)
        broker = ApprovalBroker(creature.host)
        asked = asyncio.create_task(broker(request("run_command")))
        await until(lambda: broker._open)
        [dialog] = list(broker._open)
        asked.cancel()
        await asyncio.gather(asked, return_exceptions=True)
        assert dialog.cancelled() and not broker._open


def test_approval_details_are_bounded():
    text = approval_details(request("run_command"))
    assert text.startswith("Tool: run_command (execute)")
    assert "toolSummary" not in text and "Path: /w/a.txt" in text
    big = request("run_command")
    big.tool_call["rawInput"] = {"CommandLine": "x" * 10000}
    assert len(approval_details(big)) < 4100
