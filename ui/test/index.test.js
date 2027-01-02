// Components against the SDK mock host (aliased in vitest.config.js).
import { mount } from "@vue/test-utils"
import { afterEach, expect, test, vi } from "vitest"
import { createMockHost } from "@kohakuterrarium/ui-sdk"

import en from "../i18n/en.json"
import zhCN from "../i18n/zh-CN.json"
import zhTW from "../i18n/zh-TW.json"
import register, {
  CHECK_MS,
  CreaturesTab,
  POLL_MS,
  QUOTA_GAP_MS,
  QUOTA_POLL_MS,
  QuotaStatusItem,
  SettingsSection,
  activityTone,
  bucketName,
  bucketPercent,
  bucketTone,
  contextText,
  defaultsFromForm,
  errorMessage,
  formFromDefaults,
  formatBytes,
  formatCountdown,
  formatResetTime,
  quotaSummary,
  tokensText,
} from "../index.js"

const flush = () => new Promise((resolve) => setTimeout(resolve, 0))

afterEach(() => vi.useRealTimers())

const QUOTA = {
  available: true,
  signed_in: true,
  description: "Within each group, models share a weekly limit and a 5-hour limit.",
  remaining_credits: null,
  groups: [
    {
      name: "Gemini Models",
      description: "Models within this group: Gemini 4 Neon, Gemini 4 Hydrogen",
      buckets: [
        {
          id: "gemini-weekly",
          name: "Weekly Limit Remaining",
          window: "weekly",
          remaining_fraction: 0.81,
          reset_time: "2027-01-03T01:53:01Z",
        },
        {
          id: "gemini-5h",
          name: "Five Hour Limit Remaining",
          window: "5h",
          remaining_fraction: 0.91,
          reset_time: "2026-12-31T07:01:21Z",
        },
      ],
    },
    {
      name: "Claude and GPT models",
      description: "Models within this group: Claude Opus 5.5",
      buckets: [
        {
          id: "3p-weekly",
          name: "Weekly Limit Remaining",
          window: "weekly",
          remaining_fraction: 0,
          reset_time: "2026-12-31T14:28:27Z",
        },
        {
          id: "3p-5h",
          name: "Five Hour Limit Remaining",
          window: "5h",
          disabled: true,
          remaining_fraction: 0.72,
        },
      ],
    },
  ],
  error: null,
}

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
    quota: QUOTA,
    error: null,
    login_command: "agy acp --login",
    ...extra,
  }
}

function ownerState(extra = {}, defaults = {}) {
  return {
    status: status(extra),
    checking: false,
    checking_quota: false,
    defaults,
    choices: {
      mode: ["default", "accept-edits", "auto", "plan"],
      prompt_mode: ["append", "replace"],
    },
    can_edit: true,
  }
}

function httpError(statusCode, message) {
  const error = new Error(`Request failed with status code ${statusCode}`)
  error.response = { status: statusCode, data: { detail: { error: "x", message } } }
  return error
}

test("registers the settings section, the dashboard tab and the session status item", async () => {
  const host = createMockHost({ package: "kt-agy" })
  await host.register(register)
  expect([...host.registered.settings.keys()]).toEqual(["agy"])
  expect([...host.registered.tab.keys()]).toEqual(["creatures"])
  expect([...host.registered["status-item"].keys()]).toEqual(["quota"])
})

test.each([
  ["zh-CN", zhCN],
  ["zh-TW", zhTW],
])("%s has every English text with its placeholders", (_name, bundle) => {
  const holes = (texts) =>
    Object.fromEntries(
      Object.entries(texts).map(([key, text]) => [key, (text.match(/\{\w+\}/g) || []).sort()]),
    )
  expect(holes(bundle)).toEqual(holes(en))
})

test("helpers: sizes, context, tokens, quota math, form round trip, error messages", () => {
  expect(formatBytes(512)).toBe("512 B")
  expect(formatBytes(1536)).toBe("1.5 KB")
  expect(formatBytes(5 * 1024 ** 3)).toBe("5.0 GB")
  expect(contextText({})).toBe("")
  expect(contextText({ context_used: 1000, context_size: 4000 })).toBe("1,000 / 4,000 (25%)")
  const host = createMockHost({ messages: { en } })
  const t = (k, p) => host.kt.t(k, p)
  expect(tokensText({}, t)).toBe("")
  expect(
    tokensText(
      { prompt_tokens: 1200, completion_tokens: 80, cached_tokens: 900, reasoning_tokens: 45 },
      t,
    ),
  ).toBe("in 1,200 · out 80 · cached 900 · thought 45")

  expect(bucketPercent({ remaining_fraction: 0.809 })).toBe(81)
  expect(bucketPercent({ remaining_fraction: 0.8, disabled: true })).toBeNull()
  expect(bucketPercent({ remaining_amount: 10 })).toBeNull()
  expect(bucketTone({ remaining_fraction: 0.5 })).toBe("ok")
  expect(bucketTone({ remaining_fraction: 0.15 })).toBe("warn")
  expect(bucketTone({ remaining_fraction: 0 })).toBe("error")
  expect(bucketTone({ remaining_fraction: 0.8, disabled: true })).toBe("muted")
  expect(bucketTone({ remaining_amount: 0 })).toBe("error")
  expect(bucketTone({ remaining_amount: 12 })).toBe("ok")

  expect(formatCountdown(0)).toBe("")
  expect(formatCountdown(30000)).toBe("<1m")
  expect(formatCountdown(95 * 60000)).toBe("1h 35m")
  expect(formatCountdown((2 * 1440 + 180) * 60000)).toBe("2d 3h")
  const now = Date.parse("2026-12-31T04:00:00Z")
  expect(formatResetTime("2026-12-31T07:00:00Z", t, now)).toContain("resets in 3h")
  expect(formatResetTime("2026-12-31T01:00:00Z", t, now)).toContain("resets at")

  // agy before 1.5.x with `usage` tells the limits by name only.
  expect(bucketName({ name: "Five Hour Limit Remaining" }, t)).toBe("5-hour limit")
  expect(bucketName({ name: "Weekly", window: "weekly" }, t)).toBe("Weekly limit")
  expect(bucketName({ name: "Requests Remaining" }, t)).toBe("Requests")

  expect(quotaSummary(QUOTA, "agy/gemini-4-neon")).toMatchObject({
    group: "Gemini Models",
    text: "81% · 91%",
    tone: "ok",
  })
  expect(quotaSummary(QUOTA, "claude-opus-5-5")).toMatchObject({
    group: "Claude and GPT models",
    text: "0%",
    tone: "error",
  })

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
    disable_telemetry: "",
    skip_permissions: "",
    approval_timeout: "0",
  })
  expect(defaultsFromForm(form)).toEqual({
    agy_path: null,
    system_prompt_mode: "replace",
    disable_telemetry: null,
    skip_permissions: null,
    approval_timeout: 0,
  })
  expect(formFromDefaults({ disable_telemetry: true }).disable_telemetry).toBe("true")
  expect(formFromDefaults({ skip_permissions: true }).skip_permissions).toBe("true")
  expect(defaultsFromForm({ ...form, skip_permissions: "true" }).skip_permissions).toBe(true)
  expect(activityTone("idle")).toBe("success")
  expect(activityTone("stopped")).toBe("info")
  expect(activityTone("approval")).toBe("warning")
  expect(activityTone("turn")).toBe("primary")
  expect(errorMessage(httpError(409, "in use"))).toBe("in use")
  expect(errorMessage(new Error("plain"))).toBe("plain")
})

test("settings: status, tier, quota usage, models with the current default; no per-model defaults", async () => {
  const host = createMockHost({
    messages: { en, "zh-CN": zhCN },
    owner: {
      state: ownerState({ quota: { ...QUOTA, remaining_credits: 150 } }),
      actions: { refresh_quota: () => ownerState() },
    },
  })
  const wrapper = mount(SettingsSection)
  expect(wrapper.find("[data-test=binary]").text()).toContain("/opt/agy/bin/agy")
  expect(wrapper.find("[data-test=binary]").text()).toContain("from PATH")
  expect(wrapper.find("[data-test=version]").text()).toContain("1.5.20")
  expect(wrapper.find("[data-test=signin]").text()).toContain("Signed in · Pro")
  expect(wrapper.find("[data-test=login-hint]").exists()).toBe(false)

  expect(wrapper.find("[data-test=quota-credits]").text()).toBe("AI credits: 150")
  expect(wrapper.findAll("[data-test=quota-group-row]")).toHaveLength(2)
  const buckets = wrapper.findAll("[data-test=quota-bucket]")
  expect(buckets).toHaveLength(4)
  expect(buckets[0].find("[data-test=bucket-value]").text()).toBe("81% left")
  expect(buckets[0].find("[data-test=bucket-value]").attributes("title")).toBe("19% used")
  expect(buckets[2].find("[data-test=bucket-value]").attributes("data-tone")).toBe("error")
  expect(buckets[3].find("[data-test=bucket-disabled]").text()).toBe("disabled")

  await wrapper.find("[data-test=refresh-quota]").trigger("click")
  await flush()
  expect(host.ownerCalls).toEqual([{ action: "refresh_quota", args: {} }])

  host.state.locale = "zh-CN"
  await flush()
  expect(wrapper.find("[data-test=quota-section]").text()).toContain(zhCN.quotaTitle)
  expect(buckets[0].find("[data-test=bucket-value]").text()).toContain("剩余 81%")
  expect(buckets[0].find("[data-test=bucket-name]").text()).toBe(zhCN.windowWeekly)

  expect(wrapper.findAll("[data-test=model]")).toHaveLength(2)
  expect(
    wrapper.find("[data-test=default-model]").element.closest("[data-test=model]").textContent,
  ).toContain("gemini-4-neon")
  const neon = wrapper.findAll("[data-test=model]")[0].text()
  expect(neon).toContain("Gemini 4 Neon")
  expect(neon).toContain("思考等级: low, high")
  for (const key of ["thought_level", "mode", "sandbox"])
    expect(wrapper.find(`[data-test=${key}]`).exists()).toBe(false)
  const modes = wrapper.findAll("[data-test=system_prompt_mode] option").map((o) => o.element.value)
  expect(modes).toEqual(["", "append", "replace"])
})

test("settings: old version warns; not signed in shows the login hint only", async () => {
  const host = createMockHost({
    messages: { en },
    owner: {
      state: ownerState({
        version: "1.4.9",
        supported: false,
        signed_in: null,
        models: [],
        quota: null,
      }),
      actions: {},
    },
  })
  const wrapper = mount(SettingsSection)
  expect(wrapper.find("[data-test=version]").text()).toContain("too old, kt-agy needs 1.5.0")
  host.emit("state", ownerState({ signed_in: false, tier: null, models: [], quota: null }))
  await flush()
  expect(wrapper.find("[data-test=signin]").text()).toContain("Not signed in")
  expect(wrapper.find("[data-test=login-hint] code").text()).toBe("agy acp --login")
  expect(wrapper.find("[data-test=no-models]").exists()).toBe(true)
  expect(wrapper.find("[data-test=no-quota]").exists()).toBe(true)
  host.emit(
    "state",
    ownerState({
      signed_in: null,
      error: "probe timed out",
      models: [],
      quota: { available: false, groups: [], error: "API keys have no account quota" },
    }),
  )
  await flush()
  expect(wrapper.find("[data-test=signin]").text()).toContain("probe timed out")
  expect(wrapper.find("[data-test=login-hint]").exists()).toBe(false)
  expect(wrapper.find("[data-test=quota-error]").text()).toBe("API keys have no account quota")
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

test("settings: a check whose end was not told is asked about until it is over", async () => {
  vi.useFakeTimers()
  const host = createMockHost({
    messages: { en },
    owner: { state: { ...ownerState(), checking_quota: true }, actions: {} },
  })
  const asked = vi.spyOn(host.owner, "refresh").mockImplementation(async () => {
    host.owner.state.value = ownerState()
  })
  const wrapper = mount(SettingsSection)
  expect(wrapper.find("[data-test=refresh-quota]").attributes("disabled")).toBeDefined()
  await vi.advanceTimersByTimeAsync(CHECK_MS + 10)
  expect(wrapper.find("[data-test=refresh-quota]").attributes("disabled")).toBeUndefined()
  await vi.advanceTimersByTimeAsync(CHECK_MS * 5)
  expect(asked).toHaveBeenCalledTimes(1)
  wrapper.unmount()
})

test("settings: returning from CLI login refreshes a signed-out view once", async () => {
  const signedOut = ownerState({ signed_in: false, tier: null, models: [], quota: null })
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
  host.emit("state", ownerState({ signed_in: false, tier: null, models: [], quota: null }))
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

  const reports = wrapper.find("[data-test=disable_telemetry]")
  expect(reports.findAll("option").map((o) => o.text())).toEqual(["As in agy", "Off"])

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
  usage: {
    context_used: 2000,
    context_size: 8000,
    prompt_tokens: 500,
    completion_tokens: 40,
    cached_tokens: 300,
  },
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

test("tab: quota usage, running creatures, tokens and the session link", async () => {
  const host = createMockHost({
    messages: { en },
    routes: {
      "GET /creatures": { creatures: [CREATURE] },
      "GET /quota": QUOTA,
      "GET /homes": { homes: [] },
    },
  })
  const wrapper = mount(CreaturesTab)
  await flush()
  expect(wrapper.findAll("[data-test=quota-group-row]")).toHaveLength(2)
  expect(wrapper.findAll("[data-test=creature]")).toHaveLength(1)
  expect(wrapper.find("[data-test=activity]").text()).toBe("steering")
  expect(wrapper.find("[data-test=agy-session]").text()).toBe("s-1")
  expect(wrapper.find("[data-test=model]").text()).toBe("gemini-4-hydrogen · low · agy default")
  expect(wrapper.find("[data-test=context]").text()).toBe("2,000 / 8,000 (25%)")
  expect(wrapper.find("[data-test=tokens]").text()).toBe("in 500 · out 40 · cached 300")
  expect(wrapper.find("[data-test=creature]").text()).toContain("agyc-2026")
  expect(wrapper.find("[data-test=activity]").attributes("data-tag-type")).toBe("primary")
  expect(wrapper.find("[data-test=no-homes]").exists()).toBe(true)

  await wrapper.find("[data-test=refresh-quota]").trigger("click")
  await flush()
  const quotaReqs = host.requests.filter((r) => r.path === "/quota")
  expect(quotaReqs).toHaveLength(2)
  expect(quotaReqs[1].config?.params).toEqual({ refresh: true })

  await wrapper.find("[data-test=open]").trigger("click")
  await flush()
  expect(host.openedChats).toEqual([{ sessionId: "graph_1", creatureId: "agyc_1" }])
  wrapper.unmount()
})

test("tab: polls creatures until unmounted", async () => {
  vi.useFakeTimers()
  const host = createMockHost({
    messages: { en },
    routes: {
      "GET /creatures": { creatures: [] },
      "GET /quota": QUOTA,
      "GET /homes": { homes: [] },
    },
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
      "GET /quota": QUOTA,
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

test("status-item: stays hidden in non-agy sessions without calling /quota", async () => {
  const host = createMockHost({
    package: "kt-agy",
    messages: { en },
    session: { id: "other_graph" },
    creature: { name: "plain", model: "openai/gpt-5" },
    routes: {
      "GET /creatures": { creatures: [CREATURE] },
      "GET /quota": QUOTA,
    },
  })
  const wrapper = mount(QuotaStatusItem)
  await flush()
  expect(wrapper.find("[data-test=status-pill]").exists()).toBe(false)
  expect(host.requests.some((r) => r.path === "/quota")).toBe(false)
  wrapper.unmount()
})

function agySession(extra = {}) {
  const host = createMockHost({
    package: "kt-agy",
    messages: { en },
    session: { id: "graph_1" },
    creature: { name: "agyc", model: "agy/gemini-4-hydrogen" },
    work: { sessionId: "graph_1", completed: 1 },
    routes: { "GET /creatures": { creatures: [CREATURE] }, "GET /quota": QUOTA },
    ...extra,
  })
  const asked = () => host.requests.filter((r) => r.path === "/quota")
  return { host, asked, wrapper: mount(QuotaStatusItem) }
}

test("status-item: shows the quota of the model in use, all of it on a click", async () => {
  const { host, asked, wrapper } = agySession()
  await flush()
  await flush()
  expect(wrapper.find("[data-test=status-text]").text()).toBe("agy 81% · 91%")
  expect(wrapper.find("[data-test=status-pill]").attributes("title")).toBe(
    "Gemini Models\nWeekly limit: 81% left\n5-hour limit: 91% left",
  )
  expect(wrapper.find("[data-test=status-dot]").attributes("data-tone")).toBe("ok")
  expect(wrapper.find("[data-test=status-creature]").text()).toContain("2,000 / 8,000 (25%)")

  host.state.creature = { name: "other", model: "agy/claude-opus-5-5" }
  await flush()
  expect(wrapper.find("[data-test=status-text]").text()).toBe("agy 0%")
  expect(wrapper.find("[data-test=status-dot]").attributes("data-tone")).toBe("error")

  await wrapper.find("[data-test=status-refresh]").trigger("click")
  await flush()
  expect(asked().at(-1).config?.params).toEqual({ refresh: true })
  await wrapper.find("[data-test=status-open]").trigger("click")
  expect(host.openedTabs).toEqual(["kt-agy/creatures"])
  wrapper.unmount()
})

test("status-item: asks agy once a minute at most while turns end, and rarely without", async () => {
  vi.useFakeTimers()
  const { host, asked, wrapper } = agySession()
  await vi.advanceTimersByTimeAsync(10)
  expect(asked()).toHaveLength(1)
  for (const completed of [2, 3, 4]) {
    host.state.work = { sessionId: "graph_1", completed }
    await vi.advanceTimersByTimeAsync(1000)
  }
  expect(asked()).toHaveLength(1)
  await vi.advanceTimersByTimeAsync(QUOTA_GAP_MS)
  expect(asked()).toHaveLength(2)

  // Another session in front has a count of its own.
  host.state.work = { sessionId: "graph_2", completed: 9 }
  await vi.advanceTimersByTimeAsync(QUOTA_GAP_MS * 2)
  host.state.work = { sessionId: "graph_1", completed: 4 }
  await vi.advanceTimersByTimeAsync(QUOTA_GAP_MS * 2)
  expect(asked()).toHaveLength(2)

  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true)
  try {
    await vi.advanceTimersByTimeAsync(QUOTA_POLL_MS * 5)
    expect(asked()).toHaveLength(2)
  } finally {
    hidden.mockRestore()
  }
  document.dispatchEvent(new Event("visibilitychange"))
  await vi.advanceTimersByTimeAsync(10)
  expect(asked()).toHaveLength(3)
  await vi.advanceTimersByTimeAsync(QUOTA_POLL_MS + 10)
  expect(asked()).toHaveLength(4)

  wrapper.unmount()
  await vi.advanceTimersByTimeAsync(QUOTA_POLL_MS * 3)
  expect(asked()).toHaveLength(4)
})

test.each([
  [
    {
      available: false,
      signed_in: false,
      groups: [],
      error: null,
      login_command: "agy acp --login",
    },
    "Run agy acp --login in",
  ],
  [{ available: true, signed_in: true, groups: [], error: null }, en.quotaNone],
  [{ available: false, signed_in: null, groups: [], error: "agy is odd" }, "agy is odd"],
])("status-item: says why there is no quota: %o", async (quota, text) => {
  const { wrapper } = agySession({
    routes: { "GET /creatures": { creatures: [CREATURE] }, "GET /quota": quota },
  })
  await flush()
  await flush()
  expect(wrapper.find("[data-test=status-text]").text()).toBe("agy —")
  expect(wrapper.find("[data-test=status-popover]").text()).toContain(text)
  wrapper.unmount()
})
