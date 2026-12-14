// Components against the SDK mock host (aliased in vitest.config.js).
import { mount } from "@vue/test-utils"
import { afterEach, expect, test, vi } from "vitest"
import { createMockHost } from "@kohakuterrarium/ui-sdk"

import en from "../i18n/en.json"
import register, {
  CreaturesTab,
  POLL_MS,
  SettingsSection,
  activityTone,
  contextText,
  defaultsFromForm,
  errorMessage,
  formFromDefaults,
  formatBytes,
} from "../index.js"

const flush = () => new Promise((resolve) => setTimeout(resolve, 0))

afterEach(() => vi.useRealTimers())

function status(extra = {}) {
  return {
    found: true,
    binary: "/opt/agy/bin/agy",
    source: "PATH",
    version: "1.5.20",
    min_version: "1.5.0",
    supported: true,
    signed_in: true,
    tier: "Pro",
    default_model: "gemini-4-neon",
    models: [
      { id: "gemini-4-neon", name: "Gemini 4 Neon", thought_levels: ["low", "high"] },
      { id: "gemini-4-hydrogen", name: "Gemini 4 Hydrogen", thought_levels: [] },
    ],
    thought_levels: ["low", "high"],
    error: null,
    login_command: "agy acp --login",
    ...extra,
  }
}

function ownerState(extra = {}, defaults = {}) {
  return {
    status: status(extra),
    checking: false,
    defaults,
    choices: {
      mode: ["default", "accept-edits", "auto", "plan"],
      prompt_mode: ["append", "replace"],
    },
    can_edit: true,
  }
}

function httpError(status, message) {
  const error = new Error(`Request failed with status code ${status}`)
  error.response = { status, data: { detail: { error: "x", message } } }
  return error
}

test("registers the settings section and the dashboard tab", async () => {
  const host = createMockHost({ package: "kt-agy" })
  await host.register(register)
  expect([...host.registered.settings.keys()]).toEqual(["agy"])
  expect([...host.registered.tab.keys()]).toEqual(["creatures"])
})

test("helpers: sizes, context, form round trip, error messages", () => {
  expect(formatBytes(512)).toBe("512 B")
  expect(formatBytes(1536)).toBe("1.5 KB")
  expect(formatBytes(5 * 1024 ** 3)).toBe("5.0 GB")
  expect(contextText({})).toBe("")
  expect(contextText({ context_used: 1000, context_size: 4000 })).toBe("1,000 / 4,000 (25%)")
  const defaults = {
    system_prompt_mode: "replace",
    disable_telemetry: false,
    approval_timeout: 0,
    thought_level: "low",
    mode: "plan",
    sandbox: true,
  }
  const form = formFromDefaults(defaults)
  expect(form).toEqual({
    agy_path: "",
    system_prompt_mode: "replace",
    disable_telemetry: "false",
    skip_permissions: "",
    approval_timeout: "0",
  })
  expect(defaultsFromForm(form)).toEqual({
    agy_path: null,
    system_prompt_mode: "replace",
    disable_telemetry: false,
    skip_permissions: null,
    approval_timeout: 0,
  })
  expect(formFromDefaults({ skip_permissions: true }).skip_permissions).toBe("true")
  expect(defaultsFromForm({ ...form, skip_permissions: "true" }).skip_permissions).toBe(true)
  expect(activityTone("idle")).toBe("success")
  expect(activityTone("stopped")).toBe("info")
  expect(activityTone("approval")).toBe("warning")
  expect(activityTone("turn")).toBe("primary")
  expect(errorMessage(httpError(409, "in use"))).toBe("in use")
  expect(errorMessage(new Error("plain"))).toBe("plain")
})

test("settings: status, tier, models with the current default; no per-model defaults", () => {
  createMockHost({ messages: { en }, owner: { state: ownerState(), actions: {} } })
  const wrapper = mount(SettingsSection)
  expect(wrapper.find("[data-test=binary]").text()).toContain("/opt/agy/bin/agy")
  expect(wrapper.find("[data-test=binary]").text()).toContain("from PATH")
  expect(wrapper.find("[data-test=version]").text()).toContain("1.5.20")
  expect(wrapper.find("[data-test=signin]").text()).toContain("Signed in · Pro")
  expect(wrapper.find("[data-test=login-hint]").exists()).toBe(false)
  expect(wrapper.findAll("[data-test=model]")).toHaveLength(2)
  expect(
    wrapper.find("[data-test=default-model]").element.closest("[data-test=model]").textContent,
  ).toContain("gemini-4-neon")
  const neon = wrapper.findAll("[data-test=model]")[0].text()
  expect(neon).toContain("Gemini 4 Neon")
  expect(neon).toContain("thought levels: low, high")
  for (const key of ["thought_level", "mode", "sandbox"])
    expect(wrapper.find(`[data-test=${key}]`).exists()).toBe(false)
  const modes = wrapper.findAll("[data-test=system_prompt_mode] option").map((o) => o.element.value)
  expect(modes).toEqual(["", "append", "replace"])
})

test("settings: old version warns; not signed in shows the login hint only", async () => {
  const host = createMockHost({
    messages: { en },
    owner: {
      state: ownerState({ version: "1.4.9", supported: false, signed_in: null, models: [] }),
      actions: {},
    },
  })
  const wrapper = mount(SettingsSection)
  expect(wrapper.find("[data-test=version]").text()).toContain("too old, kt-agy needs 1.5.0")
  host.emit("state", ownerState({ signed_in: false, tier: null, models: [] }))
  await flush()
  expect(wrapper.find("[data-test=signin]").text()).toContain("Not signed in")
  expect(wrapper.find("[data-test=login-hint] code").text()).toBe("agy acp --login")
  expect(wrapper.find("[data-test=no-models]").exists()).toBe(true)
  host.emit("state", ownerState({ signed_in: null, error: "probe timed out", models: [] }))
  await flush()
  expect(wrapper.find("[data-test=signin]").text()).toContain("probe timed out")
  expect(wrapper.find("[data-test=login-hint]").exists()).toBe(false)
})

test("settings: missing binary and first check in progress", async () => {
  const host = createMockHost({
    messages: { en },
    owner: {
      state: { status: null, checking: true, defaults: {}, choices: {}, can_edit: true },
      actions: {},
    },
  })
  const wrapper = mount(SettingsSection)
  expect(wrapper.find("[data-test=signin]").text()).toContain("Checking")
  expect(wrapper.find("[data-test=refresh]").attributes("disabled")).toBeDefined()
  host.emit("state", {
    ...ownerState(),
    status: { found: false, error: "Cannot find the agy binary." },
  })
  await flush()
  expect(wrapper.find("[data-test=binary]").text()).toContain("Cannot find the agy binary.")
})

test("settings: returning from CLI login refreshes a signed-out view once", async () => {
  const signedOut = ownerState({ signed_in: false, tier: null, models: [] })
  const host = createMockHost({
    messages: { en },
    owner: {
      state: { ...signedOut, status: null, checking: true },
      actions: { refresh: () => host.emit("state", ownerState()) },
    },
  })
  const wrapper = mount(SettingsSection)
  const focus = () => window.dispatchEvent(new Event("focus"))
  focus()
  host.emit("state", signedOut)
  await flush()
  expect(host.ownerCalls).toEqual([])
  expect(wrapper.find("[data-test=signin]").text()).toContain("Not signed in")

  document.dispatchEvent(new Event("visibilitychange"))
  expect(host.ownerCalls).toHaveLength(1)
  focus()
  await flush()
  expect(wrapper.find("[data-test=signin]").text()).toContain("Signed in · Pro")
  expect(wrapper.findAll("[data-test=model]")).toHaveLength(2)
  focus()
  expect(host.ownerCalls).toEqual([{ action: "refresh", args: {} }])
  wrapper.unmount()
})

test("settings: recheck cached sign-out on reopen, skip hidden and unmounted views", async () => {
  const host = createMockHost({
    messages: { en },
    owner: { state: null, actions: { refresh: () => {} } },
  })
  const wrapper = mount(SettingsSection)
  host.emit("state", ownerState({ signed_in: false, tier: null, models: [] }))
  await flush()
  expect(host.ownerCalls).toHaveLength(1)
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true)
  try {
    document.dispatchEvent(new Event("visibilitychange"))
    expect(host.ownerCalls).toHaveLength(1)
  } finally {
    hidden.mockRestore()
  }
  window.dispatchEvent(new Event("focus"))
  expect(host.ownerCalls).toHaveLength(2)
  document.dispatchEvent(new Event("visibilitychange"))
  await flush()
  expect(host.ownerCalls).toHaveLength(2)
  wrapper.unmount()
  window.dispatchEvent(new Event("focus"))
  document.dispatchEvent(new Event("visibilitychange"))
  expect(host.ownerCalls).toHaveLength(2)
})

test("settings: refresh calls the owner", async () => {
  const host = createMockHost({
    messages: { en },
    owner: { state: ownerState(), actions: { refresh: () => ownerState() } },
  })
  const wrapper = mount(SettingsSection)
  await wrapper.find("[data-test=refresh-models]").trigger("click")
  await flush()
  expect(host.ownerCalls).toEqual([{ action: "refresh", args: {} }])
})

test("settings: save sends only set keys, keeps the form, reports errors", async () => {
  let reply = { ok: true, defaults: { system_prompt_mode: "replace", approval_timeout: 30 } }
  const host = createMockHost({
    messages: { en },
    owner: { state: ownerState({}, {}), actions: { save_defaults: () => reply } },
  })
  const wrapper = mount(SettingsSection)
  expect(wrapper.find("[data-test=save]").attributes("disabled")).toBeDefined()
  await wrapper.find("[data-test=system_prompt_mode]").setValue("replace")
  await wrapper.find("[data-test=approval_timeout]").setValue("30")
  await wrapper.find("[data-test=save]").trigger("click")
  await flush()
  expect(host.ownerCalls.at(-1)).toEqual({
    action: "save_defaults",
    args: {
      defaults: {
        agy_path: null,
        system_prompt_mode: "replace",
        disable_telemetry: null,
        skip_permissions: null,
        approval_timeout: 30,
      },
    },
  })
  expect(host.notifications.at(-1)).toEqual({ message: "agy defaults saved", type: "success" })
  expect(wrapper.find("[data-test=save]").attributes("disabled")).toBeDefined()

  reply = { ok: false, message: "default system_prompt_mode must be one of ..." }
  await wrapper.find("[data-test=disable_telemetry]").setValue("true")
  await wrapper.find("[data-test=save]").trigger("click")
  await flush()
  expect(host.notifications.at(-1)).toEqual({
    message: "default system_prompt_mode must be one of ...",
    type: "error",
  })
  expect(wrapper.find("[data-test=disable_telemetry]").element.value).toBe("true")
  await wrapper.find("[data-test=revert]").trigger("click")
  expect(wrapper.find("[data-test=disable_telemetry]").element.value).toBe("")
})

test("settings: a non-admin cannot edit; the dashboard link opens the tab", async () => {
  const host = createMockHost({
    package: "kt-agy",
    messages: { en },
    owner: { state: { ...ownerState(), can_edit: false }, actions: {} },
  })
  const wrapper = mount(SettingsSection)
  expect(wrapper.find("[data-test=admin-only]").exists()).toBe(true)
  expect(wrapper.find("[data-test=system_prompt_mode]").attributes("disabled")).toBeDefined()
  await wrapper.find("[data-test=open-dashboard]").trigger("click")
  expect(host.openedTabs).toEqual(["kt-agy/creatures"])
})

const CREATURE = {
  creature_id: "agyc_1",
  name: "agyc",
  graph_id: "graph_1",
  status: "idle",
  session_name: "agyc-2026",
  agy_session_id: "s-1",
  model: "gemini-4-hydrogen",
  thought_level: "low",
  mode: null,
  activity: "steering",
  usage: { context_used: 2000, context_size: 8000 },
}

const HOMES = [
  {
    name: "agyc-aaa",
    size: 2048,
    last_used: 1700000000,
    session: "present",
    in_use: true,
    store: "/s/a.kohakutr",
  },
  {
    name: "old-bbb",
    size: 4096,
    last_used: 1600000000,
    session: "missing",
    in_use: false,
    store: "/s/gone.kohakutr",
  },
  {
    name: "legacy-ccc",
    size: 10,
    last_used: 1500000000,
    session: "unknown",
    in_use: false,
    store: null,
  },
]

test("tab: running creatures, activity, usage and the session link", async () => {
  const host = createMockHost({
    messages: { en },
    routes: { "GET /creatures": { creatures: [CREATURE] }, "GET /homes": { homes: [] } },
  })
  const wrapper = mount(CreaturesTab)
  await flush()
  expect(wrapper.findAll("[data-test=creature]")).toHaveLength(1)
  expect(wrapper.find("[data-test=activity]").text()).toBe("steering")
  expect(wrapper.find("[data-test=agy-session]").text()).toBe("s-1")
  expect(wrapper.find("[data-test=model]").text()).toBe("gemini-4-hydrogen · low · agy default")
  expect(wrapper.find("[data-test=context]").text()).toBe("2,000 / 8,000 (25%)")
  expect(wrapper.find("[data-test=creature]").text()).toContain("agyc-2026")
  expect(wrapper.find("[data-test=activity]").attributes("data-tag-type")).toBe("primary")
  expect(wrapper.find("[data-test=no-homes]").exists()).toBe(true)
  await wrapper.find("[data-test=open]").trigger("click")
  await flush()
  expect(host.openedChats).toEqual([{ sessionId: "graph_1", creatureId: "agyc_1" }])
  wrapper.unmount()
})

test("tab: polls creatures until unmounted", async () => {
  vi.useFakeTimers()
  const host = createMockHost({
    messages: { en },
    routes: { "GET /creatures": { creatures: [] }, "GET /homes": { homes: [] } },
  })
  const wrapper = mount(CreaturesTab)
  await vi.advanceTimersByTimeAsync(POLL_MS * 2 + 10)
  const polls = () => host.requests.filter((r) => r.path === "/creatures").length
  expect(polls()).toBe(3)
  wrapper.unmount()
  await vi.advanceTimersByTimeAsync(POLL_MS * 3)
  expect(polls()).toBe(3)
})

test("tab: homes are marked; removal asks first, never for a home in use", async () => {
  let homes = HOMES
  const host = createMockHost({
    messages: { en },
    confirmAnswer: false,
    routes: {
      "GET /creatures": { creatures: [] },
      "GET /homes": () => ({ homes }),
      "DELETE /homes/old-bbb": () => {
        homes = HOMES.filter((h) => h.name !== "old-bbb")
        return { ok: true, name: "old-bbb" }
      },
      "DELETE /homes/legacy-ccc": () => {
        throw httpError(409, "agy home 'legacy-ccc' belongs to a running creature")
      },
    },
  })
  const wrapper = mount(CreaturesTab)
  await flush()
  const rows = wrapper.findAll("[data-test=home]")
  expect(rows).toHaveLength(3)
  expect(rows[0].find("[data-test=in-use]").exists()).toBe(true)
  expect(rows[0].find("[data-test=remove]").attributes("disabled")).toBeDefined()
  expect(rows[1].find("[data-test=session-missing]").exists()).toBe(true)
  expect(rows[2].find("[data-test=session-unknown]").exists()).toBe(true)
  expect(wrapper.find("[data-test=orphaned]").text()).toContain("1 homes")
  expect(wrapper.find("[data-test=homes-total]").text()).toBe("3 homes, 6.0 KB")

  await rows[1].find("[data-test=remove]").trigger("click")
  await flush()
  expect(host.requests.some((r) => r.method === "DELETE")).toBe(false)

  host.state.confirmAnswer = true
  await rows[1].find("[data-test=remove]").trigger("click")
  await flush()
  await flush()
  expect(host.requests.filter((r) => r.method === "DELETE").map((r) => r.path)).toEqual([
    "/homes/old-bbb",
  ])
  expect(host.notifications.at(-1)).toEqual({ message: "Removed old-bbb", type: "success" })
  expect(wrapper.findAll("[data-test=home]")).toHaveLength(2)

  await wrapper.findAll("[data-test=home]")[1].find("[data-test=remove]").trigger("click")
  await flush()
  await flush()
  expect(host.notifications.at(-1)).toEqual({
    message: "agy home 'legacy-ccc' belongs to a running creature",
    type: "error",
  })
  wrapper.unmount()
})

test("tab: non-admins see why homes are hidden; creature errors show", async () => {
  createMockHost({
    messages: { en },
    routes: {
      "GET /creatures": () => {
        throw httpError(503, "no local engine")
      },
      "GET /homes": () => {
        throw httpError(403, "admin role required")
      },
    },
  })
  const wrapper = mount(CreaturesTab)
  await flush()
  expect(wrapper.find("[data-test=creatures-error]").text()).toBe("no local engine")
  expect(wrapper.find("[data-test=homes-error]").text()).toBe(en.homesAdminOnly)
  expect(wrapper.find("[data-test=creatures-error]").classes()).toContain("agy-error")
  expect(wrapper.find("[data-test=homes-error]").classes()).not.toContain("agy-error")
  wrapper.unmount()
})
