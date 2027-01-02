# kt-agy

A [KohakuTerrarium](https://github.com/Kohaku-Lab/KohakuTerrarium) package that
runs **your own, already signed-in Google Antigravity CLI (`agy`)** as a KT
creature: `AgyCreature`, an external creature whose reasoning loop is agy.

Needs KohakuTerrarium 2.2.5 or newer, 3.x too (the `ExternalCreature` API), and
agy 1.5.0 or newer.

## Rules this package follows

- **agy owns its loop.** agy decides which tools to call, gets their results
  and ends its turns. KT never uses agy as a model step: the `agy` backend is
  bound to `AgyCreature`, KT refuses it anywhere a model is needed, and the
  provider class only lists models, reports plan quota windows and runs
  `kt doctor`.
- It talks to agy only through supported interfaces: `agy acp` (the Agent
  Client Protocol over stdio), MCP servers, custom agents and hooks. It passes
  `--dangerously-skip-permissions` only when you set `skip_permissions`
  yourself (off by default).
- It has no login of its own. It never reads, copies or stores agy
  credentials, never calls Google APIs and never changes the agy binary. Sign
  in yourself: run `agy login` in a terminal (`agy acp --login` with an agy older than
  1.5.28); in KohakuTerrarium's app on a phone, press **Sign in** in its row under
  Settings. Where agy keeps its login is [below](#where-agy-keeps-its-files).
- It needs agy `>= 1.5.0` and checks the version before it starts agy.

## Install

```bash
kt install @kt-agy          # from TerrariumMarket
kt install ./kt-agy -e      # or a local checkout, editable
kt doctor                   # shows "agy 1.5.x at <path>" for the agy backend
```

Python dependencies: KohakuTerrarium and `mcp>=1.10`.

## Use it

Give a creature a model of the `agy` backend. That is all: selecting an agy
model builds an `AgyCreature` instead of a normal creature.

```yaml
# creatures/helper/config.yaml
name: helper
controller:
  llm: agy/gemini-helium
  extra_body:            # optional, see "Options"
    thought_level: low
    mode: default
system_prompt_file: system.md
tools:
  - glob
  - name: send_report
    type: custom
    module: ./tools.py
    class: SendReport
```

The package ships presets `agy/gemini-helium`, `agy/gemini-4-neon`,
`agy/gemini-4-carbon` and `agy/gemini-4-hydrogen`. Other models your agy offers
appear through model discovery (the model picker / `kt config`), which reads the
list agy reports.
A creature can switch to another agy model at runtime (`/model`).

The `agy` backend declares `exclusive_models: true` and
`locked_creature: true`: only agy creatures can select agy models, and an agy
creature can select only agy models. KT refuses other switches, and its model
picker hides the models that do not apply.

### Model variants: thought level, mode, sandbox

Every agy preset has three variation groups. They show as variant chips in
KT's model picker, and they work in a selector:
`agy/gemini-4-neon@thought_level=low,mode=plan,sandbox=on`.

| Group | Options | Preset default | Sets |
|---|---|---|---|
| `thought_level` | the levels agy reports for that model (shipped presets: `low` / `medium` / `high` / `xhigh`; `gemini-4-carbon` has no `xhigh`) | agy's default level for the model, else `high` | `extra_body.thought_level` |
| `mode` | `default` / `accept-edits` / `auto` / `plan` (the modes agy reports) | `default` | `extra_body.mode` |
| `sandbox` | `off` / `on` | `off` | `extra_body.sandbox` |

A preset made from model discovery gets the groups from what your agy
reports for that model (agy's thought levels differ per model: Claude models
offer `low` / `medium` / `high`, some models offer none). A variant switch on a running creature applies before its next
turn: thought level and mode change on the open agy session; a sandbox
change restarts agy when the next turn starts and resumes the same agy
session (never mid-turn). A level agy does not offer for the model fails
that turn with a clear error, and the agy session keeps its previous model and
options.

```yaml
# a preset of your own, with the same groups
- name: my-agy
  provider: agy
  model: gemini-4-neon
  extra_body: {thought_level: high, mode: default, sandbox: false}
  variation_groups:
    thought_level:
      low: {extra_body.thought_level: low}
      high: {extra_body.thought_level: high}
    mode:
      default: {extra_body.mode: default}
      plan: {extra_body.mode: plan}
    sandbox:
      "off": {extra_body.sandbox: false}
      "on": {extra_body.sandbox: true}
```

### Options

Set under `controller.extra_body` (or in a preset's `extra_body`). A
creature's own value wins over the preset's at start; a later variant switch
sets `thought_level`, `mode` and `sandbox` again, and keeps the creature's
other keys.

| Key | Default | Meaning |
|---|---|---|
| `system_prompt_mode` | `append` | `append`: KT's prompt is added to agy's own prompt (`_meta.antigravity.systemPrompt.append`). `replace`: agy runs a generated custom agent (`--agent`) whose body is KT's prompt. |
| `builtin_tools` | all | `replace` mode only: the agy built-in tools the custom agent may use (`[]` = none). KT tools are always offered; do not list `mcp_*` names. |
| `thought_level` | the preset variant | agy thinking level (`low` / `medium` / `high` / `xhigh`). Without one (a preset with no variants), the profile's `reasoning_effort` when agy offers that value. |
| `mode` | the preset variant | agy mode: `default`, `accept-edits`, `auto` or `plan`. |
| `sandbox` | the preset variant (`false`) | Start agy with `--sandbox`. |
| `add_dirs` | `[]` | Extra folders agy may use (`--add-dir`). |
| `agy_path` | PATH | The agy binary. When set, it must exist; no other agy is used instead. `KT_AGY_BIN` also works. |
| `approval_timeout` | `600` | Seconds to wait for an answer to an agy permission prompt; then it is rejected. `0` waits forever. |
| `disable_telemetry` | `false` | `false`: the choice you made in agy holds. `true`: start agy with `--disable-telemetry`, which also changes that choice for your Google account; see [What agy reports to Google](#what-agy-reports-to-google). |
| `skip_permissions` | `false` | Start agy with `--dangerously-skip-permissions`: agy runs its own tools without asking. Changing it restarts agy before the next turn. |

### Default options (Settings)

**Settings → Antigravity (agy) → Defaults for agy creatures** stores defaults
for every agy creature in `<KT config dir>/kt-agy/defaults.json`: `agy_path`,
`system_prompt_mode`, `approval_timeout`, `disable_telemetry` and
`skip_permissions`. A creature
reads them when it starts and on a model switch. A creature's `extra_body`
wins over a default; a default wins over the built-in default in the table
above. Thought level, mode and sandbox are model variants, not defaults; the
same keys in an older `defaults.json` are ignored.

A default `agy_path` must exist, like one in `extra_body`; it is also the agy
that model discovery and `kt doctor` use.

`thought_level` order, highest first: the creature's `extra_body` or the
selected variant (strict) → the profile's `reasoning_effort` → the value saved
with a resumed session → agy's own default. `mode`: `extra_body` or variant
(strict) → the saved value → agy's own default. A strict value agy does not
offer for the model fails the turn; the others are skipped with a warning.

Model, thought level and mode are applied to every agy session open (agy
resets them on open), model first: each value is checked against what agy
offers for the model just set. An explicit value agy does not offer fails the
turn with a clear error and puts the session back as it was. agy may lower a thought level by itself; the applied value is
read back and logged.

## What each KT feature maps to

| KT feature | In agy |
|---|---|
| Conversation | One `agy acp` process and one agy session per creature. Each KT turn is a `session/prompt`; text, thoughts, tool calls and usage stream back as KT output. |
| System prompt | `append` or `replace` (see Options). A changed prompt (group join, `update_system_prompt`) is applied when the next turn starts: agy is restarted and the same agy session is resumed. Never mid-turn. |
| KT tools and sub-agents | A local MCP bridge (`mcp_kt_<tool>`). Sub-agents appear as `mcp_kt_subagent_<name>` with one `task` argument. Calls run through KT's normal plugin chain and show as normal KT tool activity. Images in results reach agy. |
| Channels and triggers | Messages arrive as prompts prefixed with their origin, e.g. `[Channel 'ops' from alice]: ...`, `[Trigger timer]: ...`. Output wiring works as for any creature. |
| Steering | Input that arrives during a turn is sent as another `session/prompt`; agy folds it into the running turn. |
| Interrupt | `session/cancel`. agy stops shell commands and cancels the MCP call, which cancels the KT tool. Open approvals are answered "cancelled". |
| KT plugins (sandbox, permgate, budget, ...) | A generated `hooks.json` `PreToolUse` hook asks KT about every agy built-in tool, named after the KT tool it resembles (`run_command` -> `bash`, `read_file` -> `read`, `write_file` -> `write`, `edit_file` -> `edit`). A plugin can allow, deny (agy reports the reason and continues) or change the arguments. KT's own tools are auto-approved there, because the plugin chain already runs inside the KT tool call. |
| Approvals | agy's permission prompts become KT's own question before a tool call, in the language of the user, with its "Always allow" and "Allow everything, never ask again". What was allowed in KT is not asked about again by agy. KohakuTerrarium 2.x shows agy's own prompt as a plain card. No answer in time means reject. A reject ends agy's turn (agy behaviour). |
| Model switch | Another agy model of the creature's backend, applied before the next turn. |
| Usage | Token use per turn (input, output, cached, thought tokens) and context fill from agy. |
| Resume | The agy session id, home folder, model and settings are saved with the KT session. On resume the same home is reopened and the agy session continued with `session/resume` (no replay). If agy no longer has that session, or its home folder is gone, a new agy conversation begins with the next message, and so it does when agy loses the session while the creature runs; KohakuTerrarium 3.0 says so in the chat, 2.x only in its log. What was said before stays readable in KT, but agy does not know it. |
| Images | Input images (as `data:` URLs) are attached to prompts; images agy replies with are shown. |

### What agy reports to Google

agy sends usage reports to Google, for a creature as when you start it by hand. You
decide, in agy: type `/config` there and set **Enable Telemetry**. agy keeps that choice
with your Google account, so it holds for every agy that is signed in to the account,
creatures too. Seen with agy 1.6.7:

| Enable Telemetry | agy sends |
|---|---|
| on | the conversations themselves, your messages included, and data about its operation |
| off, or never chosen | data about its operation: starts, errors, durations, counts |

kt-agy adds nothing to this and leaves your choice alone. To switch the reports off:

- **For your account**: **Enable Telemetry** off in agy's `/config`. This is the usual way.
- **From KT**: **Usage reports to Google → Off** in the Settings section, or
  `disable_telemetry: true` in a creature's `extra_body`. agy then starts with
  `--disable-telemetry`, and that process sends neither of the two. With this flag agy also
  switches **Enable Telemetry** off for your Google account, for your own agy too, also when
  only one creature sets it. It stays off until you switch it on again in agy.
  `disable_telemetry: false` in a creature goes before **Off** in Settings; it does not
  switch on what is off in your account. The quota is read with `agy usage`, which has no
  such flag.

kt-agy 0.1.9 and older started agy with `--disable-telemetry` unless told otherwise. If you
used one of them, look in agy's `/config` whether **Enable Telemetry** is as you want it.

What you send to a model goes to Google in any case; that is how agy answers.

### Where agy keeps its files

Each creature gets an isolated agy home (`--gemini-dir`) at
`<KT config dir>/kt-agy/creatures/<name>-<id>/`: agy's config (`config/`:
generated `hooks.json`, custom agent) and data (`antigravity-cli/`, including
its conversations). kt-agy writes nothing into your own `~/.gemini`. It reads two ids there:
agy numbers each installation (`installation_id`, and `installation_uuid` in
`jetski_state.pbtxt`), and all homes on this computer, that of model discovery too, get the
ids of your own agy when agy starts in them, because they are one installation. While your
own agy has none, they share ids that KT keeps in `<KT config dir>/kt-agy/installation.json`.
The quota is read by your own agy in its own folder. You sign in once for all homes: agy
keeps the login in the keyring of the system. Without a keyring (on a
phone, in a container, over SSH, in WSL) agy keeps it in files in
`~/.gemini/antigravity-cli/`: `antigravity-oauth-token` after `agy acp --login`,
`antigravity-oauth-token-unified` after `agy login`, and the empty
`antigravity-oauth-token-unified-session`, which says that the second one counts. Each
home has links to all three. When agy renews the login while a creature runs, it puts a
file of its own in place of a link; kt-agy lays the link anew at the next turn and when
agy ends. So signing out or in with another account counts for every creature from its
next start. kt-agy never opens the files. On Windows without the keyring, the links need
the right to make symbolic links (Developer Mode). The home is kept while the KT session
can be resumed, and deleted when the creature stops without a session store. Homes of
deleted KT sessions are not removed automatically; remove them in the **agy creatures**
dashboard tab (see below). A home of a creature with a session store records its KT
session file in `kt/session.json`. Model discovery uses
`<KT config dir>/kt-agy/discovery/`.

The agy process starts with a new creature; the agy session opens on its
first turn, so it sees the creature's final prompt and tools. A resumed
creature starts agy when its saved state is restored.

## Dashboard UI

kt-agy ships a KT UI extension (the `ui:` block of `kohaku.yaml`; see KT's
`docs/en/guides/ui-extensions.md`) in English, Traditional Chinese and
Simplified Chinese (`en`, `zh-TW`, `zh-CN`). On a single-user host it is on by
default; Catalog → Installed has its switch.

**Settings → Antigravity (agy)** (owner: the package handler
`kt_agy.ui.owner:AgyUI`):

- **agy status**: the agy binary and where it was found (`agy_path` default,
  `KT_AGY_BIN`, `PATH` or `~/.local/bin`), its version (a warning below
  1.5.0), and the sign-in state with the account tier. The check is the
  same probe model discovery uses: it starts `agy acp`, opens and closes one
  session and never sends a prompt. If you see **Not signed in**, run
  the command beside it in a terminal. Settings rechecks a signed-out result
  when you return to the window or browser tab, or reopen this section.
  You can also press **Refresh** at any time.
- **Quota**: what is left of the account per group of models (5-hour and weekly
  limits, counted ones, AI credits when agy tells them) and when each limit
  starts over, from `agy usage --json` (`agy -p "/usage" --output-format json`
  on older 1.5.x builds), with a **Refresh** of its own. It shows after the
  sign-in, which does not wait for it, and is read again when you open the
  section later.
- **Models**: the models agy offers, agy's current default model, and each
  model's own thought levels.
- **Defaults for agy creatures**: see [Default options](#default-options-settings).
  Under multi-user mode only an admin can save them.

On KohakuTerrarium 3.0.3 and newer, `AgyBackend.plan_windows` (`plan_windows:
true` in `kohaku.yaml`) also feeds agy's active quota windows into KT's native
**Settings → Providers** row, `/usage` of KT's terminal interface and
`kt usage`. An account that is signed out or has no quota shows nothing there.

**agy creatures** tab (raw routes `kt_agy.ui.api:router`, served under
`/api/ext/kt-agy/`):

- **Quota**: the same limits, above your running creatures.
- **Running agy creatures** of yours in this KT: name, KT
  session, agy session id, model / thought level / mode, the last context use
  (used / size), last turn token counts (input, output, cached, thought) and
  the state (`idle`, `turn running`, `steering`, `waiting for approval`,
  `agy not running`), with **Open session**. The list refreshes every 5 seconds.
- **Saved agy homes** under `<KT config dir>/kt-agy/creatures/`: size, last
  use, and a mark when the home's KT session file no longer exists (or when a
  home has no session record). **Remove** deletes a home after a
  confirmation. A home in use (a creature of any account open in this KT, or a
  running agy of another KT) cannot be removed. When KT cannot tell because
  its creatures do not answer, all homes stay. Listing and removing homes
  need the admin rule (`require_admin`: the admin token, and the admin role
  under multi-user mode).

**Session bar status item** (`status-item` `quota`):

- Appears on the right side of the session top bar whenever the active session
  contains an `agy` creature (hidden in non-agy sessions without invoking `agy`).
- Shows what is left for the model in use, colored by how much that is. A click
  opens all limits, the context and token use of the creature in front, a
  **Refresh** and the way to the **agy creatures** tab.
- agy is asked when the session opens, a minute after the last answer at the
  earliest once a turn has ended, when you open the details, and every ten
  minutes; not while the page is hidden. All views share one answer, a failure
  too, for 60 seconds.

| Route | Purpose |
|---|---|
| `GET /api/ext/kt-agy/creatures` | the caller's running agy creatures |
| `GET /api/ext/kt-agy/quota` | account quota usage (`?refresh=true` bypasses the 60 s cache) |
| `GET /api/ext/kt-agy/homes` | saved homes (admin) |
| `DELETE /api/ext/kt-agy/homes/{name}` | remove a saved home (admin); 409 when in use, 503 when the creatures do not answer, 404 when unknown |

Owner actions (`POST /api/extensions/owner/call`, owner `package:kt-agy`):
`refresh` (check agy again, its quota after that), `refresh_quota` (re-read account
quota only) and `save_defaults` (`{"defaults": {...}}`).

## Known limits

- Files in the working folder and its parents up to the git root still load:
  `AGENTS.md`, `GEMINI.md` and `.agents/` (including its `hooks.json`).
  `--gemini-dir` isolates only the personal configuration.
- KT compaction and history edits (regenerate, edit, rewind, continuing
  another branch) are not available: agy owns the conversation.
- agy compacts on its own and does not say so. This package takes it as
  compacted when the context it reports falls to half or less; the creature's
  memory notes then go to agy again with the next message (KohakuTerrarium 3.0).
- agy sends thoughts only on some turns.
- A prompt, folder or tool-set change restarts agy at the next turn (a few
  seconds); the conversation is kept through `session/resume`.
- A session that goes on from an answer in a new one ("Go on from here in a new
  session", `/fork`) gets a copy of the agy home and, with `session/fork`, a copy of
  the agy conversation up to that answer; both then go their own ways. This needs
  agy 1.5.28, KohakuTerrarium 3.0, and an answer given with this version of kt-agy
  or a later one. Otherwise a new agy conversation begins and is given what was said
  before as text, and the chat says so. Under KohakuTerrarium 2.x both sessions go on
  in one agy conversation. Files that agy wrote into its home for the conversation are
  copied too, but the conversation names them where they were.
- The MCP bridge and hook command run with the KT process's Python
  (`sys.executable`); a packaged app whose executable is not a Python
  interpreter needs that interpreter mode. agy runs the hook command through
  `cmd /s /c` on Windows, so the hook command drops a `\\?\` prefix from that
  path.

## Package layout

| Module | Purpose |
|---|---|
| `kt_agy.creature` | `AgyCreature`: `assembly` (the class), `harness` (process, home, session, resume), `turn` (prompts, steering, interrupt, update mapping), `model` (model / thought level / mode), `tools` (KT tools and sub-agents for the bridge), `policy` (PreToolUse hook host, approvals), `status` (dashboard snapshot), `options`, `defaults` (package defaults file), `home` (homes, session records, listing, removal), `registry` (creatures open in this process), `render` (pure value translations). |
| `kt_agy.acp` | Asyncio ACP client: starts `agy acp`, checks the version, does JSON-RPC framing, routes answers and notifications, manages sessions, parses `session/update` events, builds prompt content. |
| `kt_agy.channel` | Local loopback channel between the helpers that agy starts and the KT process (token-checked TCP on `127.0.0.1`; the connection file is `0600`). |
| `kt_agy.mcp_bridge` | Stdio MCP server that agy starts; forwards tool listing and calls to a KT tool host. A cancelled MCP call cancels the KT call. A call whose connection breaks is not sent again: agy is told that its outcome is unknown. |
| `kt_agy.workspace` | Agy home layout, the installation ids, custom agent files, `hooks.json`, and the hook command that asks a KT hook host. |
| `kt_agy.kt` | What KohakuTerrarium 2.2 and 3.0 have in different places, or only 3.0 has. |
| `kt_agy.shell` | `helper.sh`: the bridge and the hook command where there is no Python to start, in KohakuTerrarium's app on a phone. KT speaks MCP and answers the hook at its end of the channel; the script only carries lines. |
| `kt_agy.provider` | The `agy` backend's class: model discovery, plan quota windows and `kt doctor` only. |
| `kt_agy.discovery` | The no-prompt `session/new` probe (models, default model, account tier) and its cache. |
| `kt_agy.quota` | Reads account quota from `agy usage --json` (or `agy -p "/usage" --output-format json`) and caches it briefly. |
| `kt_agy.ui` | Dashboard UI backend: `status` (agy status and quota check), `owner` (Settings owner), `api` (dashboard routes). The frontend is `ui/` (plain ESM, no build step). |

## agy behaviour this package relies on (agy 1.5.20)

The live tests check these (`KT_AGY_LIVE=1`):

- Text streams as `agent_message_chunk`; thoughts as `agent_thought_chunk`,
  not on every turn. `usage_update` has `{used, size}`. The `session/prompt`
  result has `stopReason` and `usage` (`inputTokens`, `outputTokens`,
  `cachedReadTokens`, `cachedWriteTokens`, `thoughtTokens`, `totalTokens`).
- MCP tools from `session/new` reach the model as `mcp_<server>_<tool>`. agy
  asks `request_permission` for each MCP call, unless a hook answers
  `auto_approve`.
- `_meta.antigravity.systemPrompt.append` adds to agy's system prompt.
- A custom agent (`--agent`) replaces agy's prompt. Its `tools` allow-list
  limits built-in tools. A name of an MCP tool in that list breaks the agent
  (the error arrives as message text with `end_turn`; `AgyCreature` reports it
  as a turn error). A custom agent sees an MCP server only when the server is
  in `session/new` `mcpServers` and is also named in the agent's frontmatter
  `mcpServers`, with `tools: {<name>: {eager: true}}`.
- A second `session/prompt` during a turn steers that turn: the first request
  answers `end_turn` at once and the turn continues under the second.
- `session/cancel` answers `cancelled`, stops running shell commands and
  cancels MCP calls.
- `session/load` replays history; `session/resume` does not. Both reset
  `model`, `thought_level` and `mode` to agy's defaults.
- A rejected permission fails the tool and ends the turn at once. A hook
  `deny` fails the tool and the turn continues. A hook `overwrite` changes the
  arguments the tool runs with (it shows in the tool output, not in the
  `tool_call` updates).

## Development

```bash
uv venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"
uv pip install --python .venv/bin/python -e ../KohakuTerrarium   # a KT checkout with the external-creature API
.venv/bin/python -m pytest tests/unit tests/integration          # scripted fake agy (tests/fakes/fake_agy.py)
KT_AGY_LIVE=1 .venv/bin/python -m pytest tests/live              # real agy, a few short prompts
black kt_agy tests && ruff check kt_agy tests
npm install && npm test && npm run format:check                    # dashboard UI (vitest + prettier)
```

`ui/test/kt-sdk/` is a copy of KT's SDK test double
(`kohakuterrarium/web_dist/ext-shared/testing/`, what `kt extension new --ui`
places there); refresh it when the SDK changes.
