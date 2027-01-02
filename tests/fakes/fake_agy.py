"""A scripted stand-in for ``agy`` used by the unit and integration tests.

``--version`` prints ``$FAKE_AGY_VERSION``. ``acp`` speaks newline-delimited
JSON-RPC on stdio. Every message it receives is appended to ``$FAKE_AGY_LOG``
(the command line first, as ``{"argv": [...]}``). ``$FAKE_AGY_MODE`` may be
``idle`` (sleep forever), ``hang`` (ignore stdin EOF), ``badproto`` or ``leaves``
(start a program with a session of its own, log ``{"left": pid}``, end at EOF) or
``no-keyring`` (its login is files in its app data, see ``account``).

A prompt's first word picks its script:

- ``echo <text>``: a thought, the text, and the prompt block kinds
- ``recall``: the earlier prompts of the session
- ``perm``: one tool call that asks ``session/request_permission``
- ``fs``: asks the client for ``fs/read_text_file``
- ``wait``: a tool call that runs until ``session/cancel``
- ``slow <seconds>``: runs, then reports every prompt that steered it
- ``stubborn <seconds>``: runs and ignores ``session/cancel``
- ``crash`` / ``junk`` / ``steer``: process exit, garbage, a short delay
- ``tool <name> <json>``: calls the KT tool ``mcp_kt_<name>`` through the
  MCP bridge in ``mcpServers``, after the ``PreToolUse`` hooks (a hook that
  exits non-zero denies the call) and (unless a
  hook auto-approves) a permission request; a reject ends the turn
- ``builtin <name> <json>``: a built-in tool call with hooks and permission
- ``whoami``: the account of ``no-keyring``
- ``sysprompt``: echoes the system prompt (append text or custom agent body)
- ``brokenagent``: an agent error delivered as message text (after a
  thought for ``thoughtbroken``)
- ``rpcerror``: the prompt request answers a JSON-RPC error
- a prompt starting ``reject-steer`` that would steer a running turn is
  refused with a JSON-RPC error and the turn goes on
- ``image`` / ``plan``: an image reply / a plan update
- ``context <n> ...``: model calls that use so many tokens of the context

A leading ``[origin]: `` (KT's channel / trigger prefix) is echoed as
``heard [origin]`` and the rest of the text picks the script. What KT puts in
front of a message, with an empty line between, does not count.

Behaviour mirrors agy 1.5.20: a prompt during a running turn steers it (the
earlier request answers ``end_turn`` at once); sessions, their history and
the session counter persist under ``--gemini-dir`` so ``session/resume``
works across processes and fails for unknown ids; every open resets
``model`` / ``thought_level`` / ``mode``; each model has its own
``thought_level`` select (none for the orchestrator), a model switch resets it
to that model's default, a level the model does not offer is a JSON-RPC
error, and ``thought_level xhigh`` is lowered to ``high``; a custom agent whose ``tools`` lists an ``mcp_`` name fails
every prompt with message text.
"""

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time

LOG = os.environ.get("FAKE_AGY_LOG")
USAGE_LOG = os.environ.get("FAKE_AGY_USAGE_LOG")
MODE = os.environ.get("FAKE_AGY_MODE", "")
QUOTA_MODE = os.environ.get("FAKE_AGY_QUOTA", "")


def argv_value(flag: str) -> str | None:
    args = sys.argv
    for i, arg in enumerate(args):
        if arg == flag and i + 1 < len(args):
            return args[i + 1]
    return None


# From this version on it copies sessions, also from an earlier message.
VERSION = os.environ.get("FAKE_AGY_VERSION", "1.5.20")
FORKS = tuple(map(int, VERSION.split("."))) >= (1, 5, 28)
UNIFIED = tuple(map(int, VERSION.split("."))) >= (1, 5, 32)
GEMINI_DIR = argv_value("--gemini-dir")
AGENT = argv_value("--agent")
APP_DATA = "antigravity-cli"
STATE_FILE = (
    os.path.join(GEMINI_DIR, APP_DATA, "fake_state.json") if GEMINI_DIR else None
)


GEMINI_LEVELS = (("low", "Low"), ("high", "High"), ("xhigh", "Extra"))
CLAUDE_LEVELS = (("low", "Low"), ("medium", "Medium"), ("high", "High"))
MODELS = {
    "gemini-4-neon": ("Gemini 4 Neon", GEMINI_LEVELS, "high"),
    "gemini-4-hydrogen": ("Gemini 4 Hydrogen", GEMINI_LEVELS, "high"),
    "claude-opus-5-5": ("Claude Opus 5.5", CLAUDE_LEVELS, "medium"),
    "gemini-pro-orchestrator": ("Gemini Pro Orchestrator", (), None),
}


def thought_option(model: str) -> dict | None:
    """The ``thought_level`` select agy reports while ``model`` is current."""
    _, levels, default = MODELS[model]
    if not levels:
        return None
    return {
        "id": "thought_level",
        "name": "Thinking Level",
        "category": "thought_level",
        "type": "select",
        "currentValue": default,
        "options": [{"value": value, "name": name} for value, name in levels],
    }


def default_options() -> list[dict]:
    return [
        {
            "id": "model",
            "name": "Model",
            "category": "model",
            "type": "select",
            "currentValue": "gemini-4-neon",
            "options": [
                {"value": value, "name": spec[0]} for value, spec in MODELS.items()
            ],
        },
        thought_option("gemini-4-neon"),
        {
            "id": "mode",
            "name": "Mode",
            "category": "mode",
            "type": "select",
            "currentValue": "default",
            "options": [
                {"value": "default", "name": "Default"},
                {"value": "accept-edits", "name": "Accept edits"},
                {"value": "auto", "name": "Auto"},
                {"value": "plan", "name": "Plan"},
            ],
        },
    ]


def set_option(options: list[dict], config_id: str, value) -> str | None:
    """Apply one ``session/set_config_option``; the error message when refused."""
    if config_id == "model":
        if value not in MODELS:
            return f'Model "{value}" is not available'
        rest = [o for o in options if o["id"] not in ("model", "thought_level")]
        options[0]["currentValue"] = value
        thought = thought_option(value)
        options[1:] = ([thought] if thought else []) + rest
        return None
    for option in options:
        if option["id"] != config_id:
            continue
        offered = [entry["value"] for entry in option["options"]]
        if value not in offered:
            model = options[0]["currentValue"]
            return f'Thinking level "{value}" is not offered for model "{MODELS[model][0]}"'
        if config_id == "thought_level" and value == "xhigh":
            value = "high"
        option["currentValue"] = value
        return None
    return f'Unknown config option "{config_id}"'


OPTIONS = default_options()

write_lock = threading.Lock()
state_lock = threading.Lock()
pending: dict[str, dict] = {}
cancelled: set[str] = set()
counter = {"session": 0, "request": 0}
history: dict[str, list[str]] = {}
sessions: dict[str, dict] = {}
active: dict[str, dict] = {}
bridges: dict[str, "McpBridge"] = {}


def log(message: dict) -> None:
    if LOG:
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(message) + "\n")


def send(message: dict) -> None:
    with write_lock:
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()


def raw(text: str) -> None:
    with write_lock:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()


def update(session_id: str, body: dict) -> None:
    send(
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {"sessionId": session_id, "update": body},
        }
    )


def chunk(session_id: str, text: str, kind: str = "agent_message_chunk") -> None:
    body = {"sessionUpdate": kind, "content": {"type": "text", "text": text}}
    if FORKS:
        body["messageId"] = f"step-{len(history.get(session_id, []))}"
    update(session_id, body)


def ask(method: str, params: dict) -> dict:
    """Send a client request and wait for its answer."""
    counter["request"] += 1
    req_id = str(counter["request"])
    event = threading.Event()
    pending[req_id] = {"event": event}
    send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
    event.wait(30)
    return pending.pop(req_id).get("reply", {})


def reply(msg_id, result=None, error=None) -> None:
    out = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        out["error"] = error
    else:
        out["result"] = result
    send(out)


# ── persistence ────────────────────────────────────────────────


def load_state() -> None:
    if not STATE_FILE or not os.path.exists(STATE_FILE):
        return
    with open(STATE_FILE, encoding="utf-8") as handle:
        data = json.load(handle)
    counter["session"] = int(data.get("counter", 0))
    history.update(data.get("history", {}))


def save_state() -> None:
    if not STATE_FILE:
        return
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with state_lock:
        data = {"counter": counter["session"], "history": history}
        with open(STATE_FILE, "w", encoding="utf-8") as handle:
            json.dump(data, handle)


def account() -> str | None:
    """Who is signed in, as agy does it without a keyring: the login is a file in the app
    data, another one when a third file says that it came from ``agy login``. A login that
    ran out is renewed: a new file takes the place of what was there.
    """
    folder = os.path.join(GEMINI_DIR or os.path.expanduser("~/.gemini"), APP_DATA)
    path = os.path.join(folder, "antigravity-oauth-token")
    if UNIFIED and os.path.exists(f"{path}-unified-session"):
        path += "-unified"
    try:
        with open(path, encoding="utf-8") as handle:
            login = json.load(handle)
    except FileNotFoundError:
        return None
    if login["expired"]:
        with open(f"{path}.tmp-1", "w", encoding="utf-8") as handle:
            json.dump({**login, "expired": False}, handle)
        os.replace(f"{path}.tmp-1", path)
    return login["account"]


# ── custom agent and hooks ─────────────────────────────────────


def agent_file() -> tuple[str, str] | None:
    """``(frontmatter, body)`` of the ``--agent`` file."""
    if not (AGENT and GEMINI_DIR):
        return None
    path = os.path.join(GEMINI_DIR, "config", "agents", f"{AGENT}.md")
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    _, front, body = text.split("---", 2)
    return front, body.strip()


def agent_broken() -> str | None:
    agent = agent_file()
    if agent is None:
        return None
    names = re.findall(r'^\s*-\s*"(mcp_[^"]+)"', agent[0], re.MULTILINE)
    if names:
        return f"failed to construct executor: tool {names[0]} not found in registry"
    return None


def kt_tools_visible(sid: str) -> bool:
    servers = sessions.get(sid, {}).get("mcp") or []
    if not any(s.get("name") == "kt" for s in servers):
        return False
    agent = agent_file()
    return agent is None or "mcpServers" in agent[0]


def run_hook_command(command: str, stdin: str) -> subprocess.CompletedProcess:
    """``command`` run as agy runs a hook: ``sh -c`` or ``cmd /s /c "..."``."""
    shell = f'cmd /s /c "{command}"' if os.name == "nt" else ["sh", "-c", command]
    return subprocess.run(
        shell, input=stdin, capture_output=True, text=True, timeout=60
    )


def run_hooks(sid: str, name: str, args: dict, call_id: str) -> dict:
    """The merged ``PreToolUse`` answer of the home's hooks for one call."""
    if not GEMINI_DIR:
        return {"decision": "allow"}
    path = os.path.join(GEMINI_DIR, "config", "hooks.json")
    if not os.path.exists(path):
        return {"decision": "allow"}
    with open(path, encoding="utf-8") as handle:
        definitions = json.load(handle)
    payload = {
        "hookEventName": "PreToolUse",
        "conversationId": sid,
        "toolCall": {"name": name, "args": args, "id": call_id},
    }
    result = {"decision": "allow"}
    for definition in definitions.values():
        for entry in definition.get("PreToolUse") or []:
            matcher = entry.get("matcher") or ""
            if matcher and not re.search(matcher, name):
                continue
            for hook in entry.get("hooks") or []:
                out = run_hook_command(hook["command"], json.dumps(payload))
                log({"hook": name, "answer": out.stdout, "code": out.returncode})
                if out.returncode != 0:
                    return {
                        "decision": "deny",
                        "reason": f"JSON hook failed: exit status {out.returncode}, "
                        f"stderr: {out.stderr.strip()}",
                    }
                answer = json.loads(out.stdout or "{}")
                if answer.get("decision"):
                    result = answer
    return result


def permission(sid: str, call: dict) -> bool:
    answer = ask(
        "session/request_permission",
        {
            "sessionId": sid,
            "toolCall": call,
            "options": [
                {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
            ],
        },
    )
    outcome = answer.get("result", {}).get("outcome", {})
    return outcome.get("optionId") == "allow"


# ── MCP client for the KT bridge ───────────────────────────────


class McpBridge:
    """A stdio MCP client to the server agy was given in ``mcpServers``."""

    def __init__(self, server: dict):
        env = dict(os.environ)
        env.update({e["name"]: e["value"] for e in server.get("env") or []})
        self.proc = subprocess.Popen(
            [server["command"], *server.get("args", [])],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env=env,
            text=True,
        )
        self.ids = 0
        self.waiting: dict[int, dict] = {}
        self.lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()
        self.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "fake-agy", "version": "1"},
            },
        )
        self.notify("notifications/initialized", {})

    def _read(self) -> None:
        for line in self.proc.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            slot = self.waiting.get(message.get("id"))
            if slot is not None:
                slot["reply"] = message
                slot["event"].set()

    def _write(self, message: dict) -> None:
        with self.lock:
            self.proc.stdin.write(json.dumps(message) + "\n")
            self.proc.stdin.flush()

    def notify(self, method: str, params: dict) -> None:
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    def start(self, method: str, params: dict) -> tuple[int, dict]:
        self.ids += 1
        slot = {"event": threading.Event()}
        self.waiting[self.ids] = slot
        self._write(
            {"jsonrpc": "2.0", "id": self.ids, "method": method, "params": params}
        )
        return self.ids, slot

    def request(self, method: str, params: dict) -> dict:
        _, slot = self.start(method, params)
        slot["event"].wait(60)
        return slot.get("reply", {})

    def close(self) -> None:
        try:
            self.proc.stdin.close()
            self.proc.wait(5)
        except Exception:
            self.proc.kill()


def bridge_for(sid: str) -> McpBridge:
    bridge = bridges.get(sid)
    if bridge is None:
        server = next(s for s in sessions[sid]["mcp"] if s.get("name") == "kt")
        bridge = bridges[sid] = McpBridge(server)
    return bridge


# ── prompt scripts ─────────────────────────────────────────────


def call_tool(sid: str, name: str, args: dict, builtin: bool) -> str:
    """One tool call; returns ``"ok"``, ``"denied"``, ``"rejected"`` or ``"cancelled"``."""
    full = name if builtin else f"mcp_kt_{name}"
    counter["request"] += 1
    call_id = f"call-{counter['request']}"
    if not builtin and not kt_tools_visible(sid):
        chunk(sid, f"tool {full} is not available")
        return "denied"
    hook = run_hooks(sid, full, args, call_id)
    call = {
        "toolCallId": call_id,
        "name": full,
        "title": full,
        "kind": "execute" if builtin else "other",
        "status": "pending",
        "rawInput": args,
    }
    update(sid, {"sessionUpdate": "tool_call", **call})
    if hook.get("decision") == "deny":
        update(
            sid,
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": call_id,
                "status": "failed",
                "rawOutput": {
                    "error": f"denied by pre-tool hook: {hook.get('reason')}"
                },
            },
        )
        chunk(sid, f"denied: {hook.get('reason')}")
        return "denied"
    args = {**args, **(hook.get("overwrite") or {})}
    if hook.get("decision") != "auto_approve" and not permission(sid, call):
        update(
            sid,
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": call_id,
                "status": "failed",
                "rawOutput": {"error": "user denied permission"},
            },
        )
        return "rejected"
    update(
        sid,
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": call_id,
            "status": "in_progress",
        },
    )
    if builtin:
        output = f"ran {name} {json.dumps(args, sort_keys=True)}"
        update(
            sid,
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": call_id,
                "status": "completed",
                "rawOutput": {"output": output, "exit_code": 0},
            },
        )
        chunk(sid, output)
        return "ok"
    bridge = bridge_for(sid)
    request_id, slot = bridge.start("tools/call", {"name": name, "arguments": args})
    while not slot["event"].wait(0.02):
        if sid in cancelled:
            bridge.notify(
                "notifications/cancelled",
                {"requestId": request_id, "reason": "cancelled"},
            )
            update(
                sid,
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": call_id,
                    "status": "failed",
                },
            )
            return "cancelled"
    result = slot["reply"].get("result", {})
    text = " ".join(
        c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"
    )
    kinds = sorted({c.get("type") for c in result.get("content", [])})
    update(
        sid,
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": call_id,
            "status": "failed" if result.get("isError") else "completed",
            "content": [{"type": "content", "content": {"type": "text", "text": text}}],
        },
    )
    chunk(sid, f"result: {text} {kinds}")
    return "ok"


def wait_or_cancel(sid: str, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while sid not in cancelled and time.monotonic() < deadline:
        time.sleep(0.02)
    return sid in cancelled


def run_prompt(msg_id, params: dict) -> None:
    sid = params["sessionId"]
    blocks = params.get("prompt") or []
    text = " ".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    history.setdefault(sid, []).append(text)
    save_state()
    text = text.rsplit("\n\n", 1)[-1]
    origin = re.match(r"^(\[[^\]]*\]): ", text)
    if origin:
        text = text[origin.end() :]
    word = text.split(" ", 1)[0]
    rest = text[len(word) + 1 :]
    stop = "end_turn"
    update(sid, {"sessionUpdate": "usage_update", "used": 0, "size": 1048576})
    if origin:
        chunk(sid, f"heard {origin.group(1)} ")
    broken = agent_broken()
    if broken:
        chunk(sid, broken)
    elif word == "echo":
        chunk(sid, "thinking...", "agent_thought_chunk")
        chunk(sid, rest)
        kinds = sorted({b.get("type") for b in blocks})
        chunk(sid, f" [{','.join(kinds)}]")
    elif word == "recall":
        chunk(sid, f"heard before: {' / '.join(history[sid][:-1]) or 'nothing'}")
    elif word == "perm":
        call = {
            "toolCallId": "c1",
            "title": "run",
            "kind": "execute",
            "status": "pending",
        }
        update(sid, {"sessionUpdate": "tool_call", **call})
        answer = ask(
            "session/request_permission",
            {
                "sessionId": sid,
                "toolCall": call,
                "options": [
                    {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                    {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
                ],
            },
        )
        outcome = answer.get("result", {}).get("outcome", {})
        chunk(sid, json.dumps(outcome, sort_keys=True))
    elif word == "fs":
        answer = ask("fs/read_text_file", {"sessionId": sid, "path": "/etc/hosts"})
        chunk(sid, str(answer.get("error", {}).get("code")))
    elif word == "wait":
        update(sid, {"sessionUpdate": "tool_call", "toolCallId": "w1", "title": "w"})
        if wait_or_cancel(sid, 10):
            update(
                sid,
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "w1",
                    "status": "failed",
                },
            )
            stop = "cancelled"
    elif word == "slow":
        if wait_or_cancel(sid, float(rest or 1)):
            stop = "cancelled"
        chunk(sid, "slow done")
    elif word == "stubborn":
        time.sleep(float(rest or 1))
        chunk(sid, "stubborn done")
    elif word == "crash":
        chunk(sid, "about to crash")
        os._exit(3)
    elif word == "junk":
        raw("this is not json")
        raw("[1, 2, 3]")
        update(sid, {"sessionUpdate": "mystery_update", "x": 1})
        send({"jsonrpc": "2.0", "method": "agy/unknown_note", "params": {}})
        chunk(sid, "survived")
    elif word == "steer":
        time.sleep(0.3)
        chunk(sid, "steered")
    elif word in ("tool", "builtin"):
        name, _, args = rest.partition(" ")
        outcome = call_tool(sid, name, json.loads(args or "{}"), word == "builtin")
        if outcome == "cancelled":
            stop = "cancelled"
    elif word == "whoami":
        chunk(sid, str(account()))
    elif word == "sysprompt":
        agent = agent_file()
        if agent is not None:
            chunk(sid, f"AGENT={agent[1]}")
        else:
            chunk(sid, f"APPEND={sessions.get(sid, {}).get('append')}")
    elif word in ("brokenagent", "thoughtbroken"):
        if word == "thoughtbroken":
            chunk(sid, "let me see", "agent_thought_chunk")
        chunk(sid, "failed to construct executor: tool mcp_kt_x not found in registry")
    elif word == "image":
        update(
            sid,
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {
                    "type": "image",
                    "mimeType": "image/png",
                    "data": "iVBORw0KGgo=",
                },
            },
        )
    elif word == "plan":
        update(
            sid,
            {
                "sessionUpdate": "plan",
                "entries": [{"content": "look", "status": "completed"}],
            },
        )
        chunk(sid, "planned")
    used = [int(number) for number in rest.split()] if word == "context" else [42]
    with state_lock:
        turn = active.pop(sid, {"msg_id": msg_id, "steers": []})
    for steered in turn["steers"]:
        chunk(sid, f" [steer: {steered}]")
    cancelled.discard(sid)
    for tokens in used:
        size = 1048576
        update(sid, {"sessionUpdate": "usage_update", "used": tokens, "size": size})
    reply(
        turn["msg_id"],
        {
            "stopReason": stop,
            "usage": {
                "inputTokens": 40,
                "outputTokens": 2,
                "cachedReadTokens": 5,
                "cachedWriteTokens": 0,
                "thoughtTokens": 3,
                "totalTokens": 47,
            },
        },
    )


def start_prompt(msg_id, params: dict) -> None:
    """Run a prompt, or steer the turn already running in that session."""
    sid = params["sessionId"]
    first = (params.get("prompt") or [{}])[0].get("text", "")
    if first.startswith("rpcerror"):
        reply(msg_id, error={"code": -32603, "message": "model overloaded"})
        return
    with state_lock:
        turn = active.get(sid)
        if turn is not None:
            text = " ".join(
                b.get("text", "")
                for b in params.get("prompt") or []
                if b.get("type") == "text"
            )
            text = text.rpartition("\n\n")[2]
            if text.startswith("reject-steer"):
                reply(msg_id, error={"code": -32603, "message": "cannot steer now"})
                return
            history.setdefault(sid, []).append(text)
            turn["steers"].append(text)
            superseded, turn["msg_id"] = turn["msg_id"], msg_id
            reply(superseded, {"stopReason": "end_turn"})
            return
        active[sid] = {"msg_id": msg_id, "steers": []}
    threading.Thread(target=run_prompt, args=(msg_id, params), daemon=True).start()


def session_result(sid: str) -> dict:
    options = default_options()
    sessions.setdefault(sid, {})["options"] = options
    return {
        "sessionId": sid,
        "configOptions": options,
        "_meta": {"antigravity": {"tier": {"name": "Fake Tier", "id": "fake"}}},
    }


def open_session(sid: str, params: dict) -> None:
    meta = params.get("_meta") or {}
    append = ((meta.get("antigravity") or {}).get("systemPrompt") or {}).get("append")
    record = sessions.setdefault(sid, {})
    record["append"] = append
    record["mcp"] = params.get("mcpServers") or []
    old = bridges.pop(sid, None)
    if old is not None:
        old.close()


def handle(message: dict) -> None:
    method = message.get("method")
    msg_id = message.get("id")
    params = message.get("params") or {}
    if method is None:
        slot = pending.get(str(msg_id))
        if slot is not None:
            slot["reply"] = message
            slot["event"].set()
        return
    match method:
        case "initialize":
            version = 2 if MODE == "badproto" else 1
            reply(
                msg_id,
                {
                    "protocolVersion": version,
                    "agentCapabilities": {
                        "loadSession": True,
                        "promptCapabilities": {
                            "image": True,
                            "audio": False,
                            "embeddedContext": True,
                        },
                        "sessionCapabilities": {
                            "resume": {},
                            "close": {},
                            "load": {},
                            "list": {},
                            **({"fork": {}} if FORKS else {}),
                        },
                        "_meta": {"antigravity": {"systemPrompt": {"append": True}}},
                    },
                    "agentInfo": {"name": "Fake ACP", "version": "1.5.20"},
                    "authMethods": [{"id": "oauth-personal", "name": "Google"}],
                },
            )
        case "session/new":
            needs = os.path.basename(params.get("cwd") or "") == "needs-auth"
            if needs or MODE == "no-keyring" and account() is None:
                reply(
                    msg_id, error={"code": -32000, "message": "Authentication required"}
                )
                return
            counter["session"] += 1
            sid = f"s-{counter['session']}"
            history.setdefault(sid, [])
            save_state()
            open_session(sid, params)
            reply(msg_id, session_result(sid))
            update(
                sid,
                {
                    "sessionUpdate": "available_commands_update",
                    "availableCommands": [{"name": "goal"}],
                },
            )
        case "session/set_config_option":
            sid = params["sessionId"]
            options = sessions.get(sid, {}).get("options") or OPTIONS
            error = set_option(options, params.get("configId"), params.get("value"))
            if error:
                reply(msg_id, error={"code": -32602, "message": error})
                return
            update(
                sid,
                {"sessionUpdate": "config_option_update", "configOptions": options},
            )
            reply(msg_id, {"configOptions": options})
        case "session/prompt":
            start_prompt(msg_id, params)
        case "session/cancel":
            cancelled.add(params.get("sessionId"))
        case "session/load":
            sid = params["sessionId"]
            open_session(sid, params)
            update(
                sid,
                {
                    "sessionUpdate": "user_message_chunk",
                    "content": {"type": "text", "text": "earlier question"},
                },
            )
            chunk(sid, "earlier answer")
            reply(msg_id, session_result(sid))
        case "session/resume":
            sid = params["sessionId"]
            if STATE_FILE and sid not in history:
                reply(
                    msg_id,
                    error={"code": -32002, "message": f"session {sid} not found"},
                )
                return
            open_session(sid, params)
            reply(msg_id, session_result(sid))
        case "session/fork" if FORKS:
            meta = params.get("_meta") or {}
            air = (meta.get("jetbrains") or {}).get("air") or {}
            fork, said = air.get("fork") or {}, history.get(params["sessionId"])
            if said is None:
                reply(msg_id, error={"code": -32002, "message": "Session not found"})
                return
            steps = {f"step-{n}": n for n in range(1, len(said) + 1)}
            upto = len(said)
            if fork.get("version") == 1:
                upto = steps.get(fork.get("messageId"))
            if upto is None:
                reply(msg_id, error={"code": -32602, "message": "unknown messageId"})
                return
            counter["session"] += 1
            sid = f"s-{counter['session']}"
            history[sid] = said[:upto]
            save_state()
            open_session(sid, params)
            reply(msg_id, session_result(sid))
        case "session/list":
            reply(
                msg_id,
                {
                    "sessions": [
                        {"sessionId": "s-1", "cwd": params.get("cwd"), "title": "t"}
                    ]
                },
            )
        case "session/close":
            bridge = bridges.pop(params.get("sessionId"), None)
            if bridge is not None:
                bridge.close()
            reply(msg_id, {})
        case _:
            if msg_id is not None:
                reply(msg_id, error={"code": -32601, "message": f"no {method}"})


def usage_payload(extra_data: dict | None = None) -> dict:
    data = {
        "description": "Within each group, models share a weekly limit and a 5-hour limit.",
        "groups": [
            {
                "name": "Gemini Models",
                "description": "Models within this group: Gemini 4 Neon, Gemini 4 Hydrogen",
                "buckets": [
                    {
                        "id": "gemini-weekly",
                        "name": "Weekly Limit Remaining",
                        "window": "weekly",
                        "remaining_fraction": 0.81,
                        "reset_time": "2027-01-03T01:53:01Z",
                    },
                    {
                        "id": "gemini-5h",
                        "name": "Five Hour Limit Remaining",
                        "window": "5h",
                        "remaining_fraction": 0.91,
                        "reset_time": "2026-12-31T07:01:21Z",
                    },
                ],
            },
            {
                "name": "Claude and GPT models",
                "description": "Models within this group: Claude Opus 5.5",
                "buckets": [
                    {
                        "id": "3p-weekly",
                        "name": "Weekly Limit Remaining",
                        "window": "weekly",
                        "remaining_fraction": 0.0,
                        "reset_time": "2026-12-31T14:28:27Z",
                    },
                    {
                        "id": "3p-5h",
                        "name": "Five Hour Limit Remaining",
                        "window": "5h",
                        "disabled": True,
                        "remaining_fraction": 0.72,
                    },
                ],
            },
        ],
        **(extra_data or {}),
    }
    return {
        "conversation_id": "",
        "status": "SUCCESS",
        "response": (
            "Gemini Models\tWeekly Limit Remaining\t81%\t2027-01-03T01:53:01Z\n"
            "Gemini Models\tFive Hour Limit Remaining\t91%\t2026-12-31T07:01:21Z\n"
            "Claude and GPT models\tWeekly Limit Remaining\t0%\t2026-12-31T14:28:27Z\n"
            "Claude and GPT models\tFive Hour Limit Remaining\tdisabled\t\n"
        ),
        "command": {"name": "usage", "data": data},
    }


def run_usage() -> None:
    if USAGE_LOG:
        with open(USAGE_LOG, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"argv": sys.argv[1:]}) + "\n")
    is_subcommand = sys.argv[1:2] == ["usage"]
    if QUOTA_MODE == "legacy" and is_subcommand:
        sys.stderr.write('Error: unexpected argument "usage".\n')
        sys.exit(2)
    if QUOTA_MODE == "auth" or (MODE == "no-keyring" and account() is None):
        sys.stderr.write(
            "Error: Please sign in to view account usage. Launch the CLI without "
            "arguments to sign in.\n"
        )
        sys.exit(1)
    if QUOTA_MODE == "apikey":
        sys.stderr.write(
            "\x1b[31mAccount quota is not available when signed in with GEMINI_API_KEY.\x1b[0m\n"
        )
        sys.exit(2)
    if QUOTA_MODE == "badjson":
        print("not json at all")
        return
    if QUOTA_MODE == "tsv":
        payload = usage_payload()
        payload.pop("command")
        print(json.dumps(payload))
        return
    if QUOTA_MODE == "credits":
        payload = usage_payload(
            {
                "remaining_credits": 250,
                "groups": [
                    {
                        "name": "Special Models",
                        "buckets": [
                            {
                                "id": "counted",
                                "name": "Requests Remaining",
                                "remaining_amount": 40,
                            },
                            {"id": "unknown", "name": "Preview Limit"},
                        ],
                    }
                ],
            }
        )
        print(json.dumps(payload))
        return
    print(json.dumps(usage_payload()))


def main() -> None:
    if "--version" in sys.argv:
        print(f"agy {os.environ.get('FAKE_AGY_VERSION', '1.5.20')}")
        return
    if sys.argv[1:2] == ["usage"] or ("-p" in sys.argv and "/usage" in sys.argv):
        run_usage()
        return
    log({"argv": sys.argv[1:]})
    load_state()
    if MODE == "idle":
        while True:
            time.sleep(1)
    if MODE == "hang":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    if MODE == "leaves":
        quiet = dict.fromkeys(("stdin", "stdout", "stderr"), subprocess.DEVNULL)
        wait = [sys.executable, "-c", "import time; time.sleep(60)"]
        left = subprocess.Popen(wait, start_new_session=True, **quiet)
        log({"left": left.pid})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        log(message)
        handle(message)
    for bridge in list(bridges.values()):
        bridge.close()
    if MODE == "hang":
        while True:
            time.sleep(1)


if __name__ == "__main__":
    main()
