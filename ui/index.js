// kt-agy dashboard UI. Plain ESM: the dashboard supplies `vue` and the SDK.
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue"
import { ElInput, ElOption, ElPopover, ElSelect, ElTag } from "element-plus"
import {
  ActionButton,
  SettingsGroup,
  SettingsRow,
  confirm,
  defineExtension,
  notify,
  openChat,
  useCreature,
  useExtension,
  useOwner,
  useSession,
  useWorkContext,
} from "@kohakuterrarium/ui-sdk"

export const POLL_MS = 5000
// The session bar asks for the quota this long after the last answer, and sooner after a turn.
export const QUOTA_POLL_MS = 600000
export const QUOTA_GAP_MS = 60000
export const CHECK_MS = 3000

/** Bytes as a short human size. */
export function formatBytes(bytes) {
  const n = Number(bytes) || 0
  if (n < 1024) return `${n} B`
  const units = ["KB", "MB", "GB", "TB"]
  let value = n / 1024
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit++
  }
  return `${value.toFixed(value < 10 ? 1 : 0)} ${units[unit]}`
}

/** "used / size (pct%)" from a usage dict, or "" when agy has not reported it. */
export function contextText(usage) {
  const used = usage?.context_used
  const size = usage?.context_size
  if (used == null) return ""
  if (!size) return `${used.toLocaleString("en-US")}`
  const pct = Math.round((used / size) * 100)
  return `${used.toLocaleString("en-US")} / ${size.toLocaleString("en-US")} (${pct}%)`
}

/** Short per-turn token breakdown from a creature usage dict, or "". */
export function tokensText(usage, t = (k, p) => `${k}:${JSON.stringify(p)}`) {
  if (!usage || (usage.prompt_tokens == null && usage.completion_tokens == null)) return ""
  const fmt = (n) => Number(n || 0).toLocaleString("en-US")
  const parts = [
    t("tokensInOut", {
      prompt: fmt(usage.prompt_tokens),
      completion: fmt(usage.completion_tokens),
    }),
  ]
  if (usage.cached_tokens) parts.push(t("tokensCached", { cached: fmt(usage.cached_tokens) }))
  if (usage.reasoning_tokens)
    parts.push(t("tokensReasoning", { reasoning: fmt(usage.reasoning_tokens) }))
  return parts.join(" · ")
}

/** Local date and time of a unix timestamp (seconds). */
export function formatTime(ts) {
  if (!ts) return ""
  const d = new Date(ts * 1000)
  const pad = (n) => String(n).padStart(2, "0")
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/** Remaining integer percentage (0..100) of a quota bucket, or null when not percentage-based. */
export function bucketPercent(bucket) {
  if (!bucket || bucket.disabled || typeof bucket.remaining_fraction !== "number") return null
  if (!Number.isFinite(bucket.remaining_fraction)) return null
  const clamped = Math.max(0, Math.min(1, bucket.remaining_fraction))
  return Math.round(clamped * 100)
}

/** Visual tone ("ok" | "warn" | "error" | "muted") of a quota bucket. */
export function bucketTone(bucket) {
  if (!bucket || bucket.disabled) return "muted"
  const pct = bucketPercent(bucket)
  if (pct != null) {
    if (pct <= 0) return "error"
    if (pct <= 20) return "warn"
    return "ok"
  }
  if (typeof bucket.remaining_amount === "number" && Number.isFinite(bucket.remaining_amount)) {
    return bucket.remaining_amount <= 0 ? "error" : "ok"
  }
  return "muted"
}

const UNITS = { day: "d", hour: "h", minute: "m" }

/** Compact countdown ("2d 13h", "3h 15m", "12m", "<1m") from milliseconds. */
export function formatCountdown(ms, units = UNITS) {
  if (!Number.isFinite(ms) || ms <= 0) return ""
  const totalMinutes = Math.floor(ms / 60000)
  if (totalMinutes < 1) return `<1${units.minute}`
  const days = Math.floor(totalMinutes / 1440)
  const hours = Math.floor((totalMinutes % 1440) / 60)
  const minutes = totalMinutes % 60
  const parts = days > 0 ? [[days, "day"]] : []
  if (hours > 0) parts.push([hours, "hour"])
  if (!days && minutes > 0) parts.push([minutes, "minute"])
  return parts.map(([count, unit]) => `${count}${units[unit]}`).join(" ")
}

/** Reset countdown and local timestamp of an ISO reset_time string, or "". */
export function formatResetTime(resetTime, t, nowMs = Date.now()) {
  if (!resetTime) return ""
  const parsed = Date.parse(resetTime)
  if (!Number.isFinite(parsed)) return String(resetTime)
  const local = formatTime(parsed / 1000)
  const units = { day: t("unitDay"), hour: t("unitHour"), minute: t("unitMinute") }
  const countdown = formatCountdown(parsed - nowMs, units)
  return countdown
    ? t("quotaResetIn", { countdown, time: local })
    : t("quotaResetAt", { time: local })
}

const WINDOWS = [
  ["window5h", "5h", /^(five|5)[\s-]*h/i],
  ["windowWeekly", "weekly", /^weekly/i],
]

/** What a quota bucket is called: the known limits in the user's language, others as agy says. */
export function bucketName(bucket, t) {
  const known = WINDOWS.find(([, id, name]) => bucket.window === id || name.test(bucket.name || ""))
  return known ? t(known[0]) : String(bucket.name || "").replace(/\s+remaining$/i, "")
}

/** The models of a quota group in the user's language, or agy's own words on it. */
export function groupText(group, t) {
  const models = /^models within this group:\s*(.+)$/i.exec(group.description || "")
  return models ? t("quotaModels", { models: models[1] }) : group.description || ""
}

/** Why there are no quota bars to show. */
export function quotaMessage(quota, t) {
  if (!quota) return t("noQuota")
  if (quota.error) return quota.error
  if (quota.signed_in === false)
    return t("quotaSignedOut", { command: quota.login_command || "agy login" })
  return t(quota.available ? "quotaNone" : "noQuota")
}

const TONE_RANK = { muted: 0, ok: 1, warn: 2, error: 3 }

/** Pick the quota group matching `model` (if any) and summarize its active buckets for the session bar. */
export function quotaSummary(quota, model = "") {
  const groups = quota?.groups
  if (!Array.isArray(groups) || !groups.length) return null
  const clean = String(model || "")
    .replace(/^agy\//i, "")
    .toLowerCase()
  let chosen = null
  if (clean.includes("claude") || clean.includes("gpt")) {
    chosen = groups.find((g) => /claude|gpt/i.test(g.name))
  } else if (clean) {
    chosen = groups.find((g) => /gemini/i.test(g.name))
  }
  const group = chosen || groups[0]
  const active = (group.buckets || []).filter((b) => !b.disabled)
  const buckets = active.length ? active : group.buckets || []
  const labels = []
  let tone = "muted"
  for (const bucket of buckets) {
    const pct = bucketPercent(bucket)
    if (pct != null) labels.push(`${pct}%`)
    else if (typeof bucket.remaining_amount === "number") labels.push(`${bucket.remaining_amount}`)
    const nextTone = bucketTone(bucket)
    if (TONE_RANK[nextTone] > TONE_RANK[tone]) tone = nextTone
  }
  return { group: group.name, text: labels.join(" · ") || "—", tone, buckets }
}

/** The message of an axios / owner error. */
export function errorMessage(error) {
  const detail = error?.response?.data?.detail
  if (detail && typeof detail === "object" && detail.message) return detail.message
  if (typeof detail === "string") return detail
  return error?.message || String(error)
}

const BOOL_KEYS = ["disable_telemetry", "skip_permissions"]
const TEXT_KEYS = ["agy_path", "system_prompt_mode"]

/** The editable form of a saved defaults dict (every field a string). */
export function formFromDefaults(defaults = {}) {
  const form = {}
  for (const key of TEXT_KEYS) form[key] = defaults[key] ?? ""
  for (const key of BOOL_KEYS) form[key] = key in defaults ? String(!!defaults[key]) : ""
  // KT can only switch the reports off; without that the choice made in agy holds.
  if (form.disable_telemetry === "false") form.disable_telemetry = ""
  form.approval_timeout = defaults.approval_timeout == null ? "" : String(defaults.approval_timeout)
  return form
}

/** The defaults dict to save from the form; unset fields are null. */
export function defaultsFromForm(form) {
  const out = {}
  for (const key of TEXT_KEYS) out[key] = String(form[key] ?? "").trim() || null
  for (const key of BOOL_KEYS) out[key] = form[key] === "" ? null : form[key] === "true"
  const timeout = String(form.approval_timeout ?? "").trim()
  out.approval_timeout = timeout === "" ? null : Number(timeout)
  return out
}

/** Status-tag tone of a creature's activity. */
export function activityTone(activity) {
  if (activity === "idle") return "success"
  if (activity === "stopped") return "info"
  if (activity === "approval") return "warning"
  return "primary"
}

export const QuotaGroups = {
  name: "AgyQuotaGroups",
  components: { ElTag },
  props: {
    quota: { type: Object, default: null },
    compact: { type: Boolean, default: false },
  },
  setup() {
    const kt = useExtension()
    const t = (key, params) => kt.t(key, params)
    const now = ref(Date.now())
    let clock = null
    onMounted(() => {
      clock = setInterval(() => (now.value = Date.now()), 30000)
    })
    onBeforeUnmount(() => clearInterval(clock))
    function bucketLabel(bucket) {
      if (bucket.disabled) return kt.t("quotaDisabled")
      const pct = bucketPercent(bucket)
      if (pct != null) return kt.t("quotaRemaining", { pct })
      if (typeof bucket.remaining_amount === "number")
        return kt.t("quotaAmountRemaining", {
          amount: bucket.remaining_amount.toLocaleString("en-US"),
        })
      return kt.t("quotaUnavailable")
    }
    function usedLabel(bucket) {
      const pct = bucketPercent(bucket)
      return pct == null ? "" : kt.t("quotaUsed", { pct: Math.max(0, 100 - pct) })
    }
    function resetLabel(bucket) {
      if (bucket.disabled && bucket.description) return ""
      return formatResetTime(bucket.reset_time, t, now.value)
    }
    return {
      kt,
      bucketPercent,
      bucketTone,
      bucketLabel,
      usedLabel,
      resetLabel,
      nameOf: (bucket) => bucketName(bucket, t),
      textOf: (group) => groupText(group, t),
    }
  },
  template: `
    <div class="agy-quota-groups" :class="{ 'agy-quota-groups--compact': compact }" data-test="quota-groups">
      <div v-for="group in quota?.groups || []" :key="group.name" class="agy-quota-group" data-test="quota-group-row">
        <div class="agy-quota-group-head">
          <span class="agy-quota-group-name" data-test="quota-group-name">{{ group.name }}</span>
          <p v-if="textOf(group) && !compact" class="kt-text-caption agy-hint">{{ textOf(group) }}</p>
        </div>
        <div class="agy-quota-buckets">
          <div v-for="bucket in group.buckets || []" :key="bucket.id" class="agy-quota-bucket" data-test="quota-bucket">
            <div class="agy-quota-bucket-top">
              <span class="agy-quota-bucket-name" data-test="bucket-name">{{ nameOf(bucket) }}</span>
              <ElTag v-if="bucket.disabled" size="small" effect="plain" type="info" data-test="bucket-disabled">{{ kt.t("quotaDisabled") }}</ElTag>
              <span v-else class="agy-quota-bucket-value" :data-tone="bucketTone(bucket)" :title="usedLabel(bucket)" data-test="bucket-value">{{ bucketLabel(bucket) }}</span>
            </div>
            <div v-if="bucketPercent(bucket) != null" class="agy-quota-track" data-test="bucket-bar">
              <div class="agy-quota-fill" :data-tone="bucketTone(bucket)" :style="{ width: bucketPercent(bucket) + '%' }" />
            </div>
            <p v-if="resetLabel(bucket)" class="kt-text-caption agy-hint" data-test="bucket-reset">{{ resetLabel(bucket) }}</p>
            <p v-else-if="bucket.description && (bucket.disabled || !compact)" class="kt-text-caption agy-hint" data-test="bucket-note">{{ bucket.description }}</p>
          </div>
        </div>
      </div>
    </div>`,
}

const CONTROLS = {
  ActionButton,
  ElInput,
  ElOption,
  ElPopover,
  ElSelect,
  ElTag,
  QuotaGroups,
  SettingsGroup,
  SettingsRow,
}

export const SettingsSection = {
  name: "AgySettings",
  components: CONTROLS,
  setup() {
    const kt = useExtension()
    const owner = useOwner()
    const busy = ref("")
    const state = computed(() => owner.state.value || {})
    const status = computed(() => state.value.status || null)
    const checking = computed(() => !!state.value.checking || !status.value)
    const checkingQuota = computed(() => !!state.value.checking_quota || checking.value)
    const promptModes = computed(() => state.value.choices?.prompt_mode || [])
    const models = computed(() => status.value?.models || [])
    const quota = computed(() => status.value?.quota || null)
    const form = reactive(formFromDefaults({}))
    const saved = ref(JSON.stringify(formFromDefaults({})))
    const dirty = computed(() => JSON.stringify({ ...form }) !== saved.value)

    watch(
      () => state.value.defaults,
      (defaults) => {
        const next = formFromDefaults(defaults || {})
        if (!dirty.value) Object.assign(form, next)
        saved.value = JSON.stringify(next)
      },
      { immediate: true },
    )

    const binary = computed(() => {
      const s = status.value
      if (!s) return { text: kt.t("checking"), tone: "muted" }
      if (!s.found) return { text: s.error || kt.t("notFound"), tone: "error" }
      return { text: s.binary, tone: "ok", hint: kt.t(`source.${s.source}`) }
    })
    const version = computed(() => {
      const s = status.value
      if (!s) return { text: kt.t("checking"), tone: "muted" }
      if (!s.version) return { text: (s.found && s.error) || kt.t("unknown"), tone: "muted" }
      if (s.supported === false)
        return {
          text: kt.t("versionTooOld", { version: s.version, min: s.min_version }),
          tone: "warn",
        }
      return { text: s.version, tone: "ok" }
    })
    const signin = computed(() => {
      const s = status.value
      if (checking.value) return { text: kt.t("checking"), tone: "muted" }
      if (s?.signed_in === true)
        return {
          text: s.tier ? kt.t("signedInTier", { tier: s.tier }) : kt.t("signedIn"),
          tone: "ok",
        }
      if (s?.signed_in === false) return { text: kt.t("notSignedIn"), tone: "warn", login: true }
      if (s?.supported && s?.error) return { text: s.error, tone: "error" }
      return { text: kt.t("unknown"), tone: "muted" }
    })

    function modelHint(model) {
      const parts = []
      if (model.name && model.name !== model.id) parts.push(model.id)
      if (model.thought_levels?.length)
        parts.push(`${kt.t("thoughtLevels")}: ${model.thought_levels.join(", ")}`)
      return parts.join(" · ")
    }

    async function refresh() {
      busy.value = "refresh"
      try {
        await owner.call("refresh")
      } catch (error) {
        notify(errorMessage(error), "error")
      } finally {
        busy.value = ""
      }
    }

    async function refreshQuota() {
      busy.value = "quota"
      try {
        await owner.call("refresh_quota")
      } catch (error) {
        notify(errorMessage(error), "error")
      } finally {
        busy.value = ""
      }
    }

    // The push that ends a check is missed when it comes before this page listens.
    let recheck = null
    watch(
      checkingQuota,
      (waiting) => {
        clearInterval(recheck)
        if (waiting) recheck = setInterval(() => owner.refresh(), CHECK_MS)
      },
      { immediate: true },
    )
    onBeforeUnmount(() => clearInterval(recheck))

    // CLI login happens outside KT. Reuse the manual probe only when the
    // user returns to a signed-out view, never on a background timer.
    function recheckSignIn() {
      if (document.hidden || busy.value || checking.value) return
      if (status.value?.signed_in === false) refresh()
    }

    // The first owner snapshot can be cached. Later pushes include the
    // result of our own probe, so never retry in response to those.
    watch(
      owner.state,
      (next, previous) => {
        if (next && !previous) recheckSignIn()
      },
      { immediate: true },
    )
    onMounted(() => {
      window.addEventListener("focus", recheckSignIn)
      document.addEventListener("visibilitychange", recheckSignIn)
    })
    onBeforeUnmount(() => {
      window.removeEventListener("focus", recheckSignIn)
      document.removeEventListener("visibilitychange", recheckSignIn)
    })

    async function save() {
      busy.value = "save"
      try {
        const result = await owner.call("save_defaults", { defaults: defaultsFromForm(form) })
        if (result?.ok === false) {
          notify(result.message || kt.t("saveFailed"), "error")
          return
        }
        const next = formFromDefaults(result?.defaults || {})
        Object.assign(form, next)
        saved.value = JSON.stringify(next)
        notify(kt.t("saved"), "success")
      } catch (error) {
        notify(errorMessage(error), "error")
      } finally {
        busy.value = ""
      }
    }

    function revert() {
      Object.assign(form, JSON.parse(saved.value))
    }

    return {
      kt,
      busy,
      state,
      status,
      checking,
      checkingQuota,
      promptModes,
      models,
      quota,
      quotaText: computed(() => quotaMessage(quota.value, (k, p) => kt.t(k, p))),
      form,
      dirty,
      binary,
      version,
      signin,
      modelHint,
      refresh,
      refreshQuota,
      save,
      revert,
      openDashboard: () => kt.openTab("creatures"),
    }
  },
  template: `
    <div class="agy-stack">
      <SettingsGroup :title="kt.t('statusTitle')" :description="kt.t('statusHint')">
        <template #action>
          <ActionButton size="sm" icon="i-carbon-renew" data-test="refresh" :disabled="!!busy || checking" @click="refresh">{{ checking ? kt.t("checking") : kt.t("refresh") }}</ActionButton>
        </template>
        <SettingsRow :title="kt.t('binary')" :hint="binary.hint" :status="binary.text" :tone="binary.tone" data-test="binary" />
        <SettingsRow :title="kt.t('version')" :status="version.text" :tone="version.tone" data-test="version" />
        <SettingsRow :title="kt.t('signIn')" :status="signin.text" :tone="signin.tone" data-test="signin">
          <template #detail>
            <p v-if="signin.login" class="kt-text-caption agy-hint" data-test="login-hint">{{ kt.t("loginHint") }} <code>{{ status?.login_command || "agy login" }}</code></p>
          </template>
        </SettingsRow>
      </SettingsGroup>

      <SettingsGroup :title="kt.t('quotaTitle')" :description="kt.t('quotaHint')" data-test="quota-section">
        <template #action>
          <div class="agy-group-actions">
            <ElTag v-if="quota?.remaining_credits != null" size="small" effect="plain" data-test="quota-credits">{{ kt.t("quotaCredits", { credits: quota.remaining_credits }) }}</ElTag>
            <ActionButton size="sm" icon="i-carbon-renew" data-test="refresh-quota" :disabled="!!busy || checkingQuota" @click="refreshQuota">{{ checkingQuota ? kt.t("checking") : kt.t("refresh") }}</ActionButton>
          </div>
        </template>
        <QuotaGroups v-if="quota?.groups?.length" :quota="quota" />
        <p v-else-if="checkingQuota && !quota" class="kt-text-body agy-empty agy-quota-wait" data-test="quota-wait">{{ kt.t("checking") }}</p>
        <p v-else class="kt-text-body agy-empty" :data-test="quota?.error ? 'quota-error' : 'no-quota'">{{ quotaText }}</p>
      </SettingsGroup>

      <SettingsGroup :title="kt.t('modelsTitle')" :description="kt.t('modelsHint')">
        <template #action>
          <ActionButton size="sm" icon="i-carbon-renew" data-test="refresh-models" :disabled="!!busy || checking" @click="refresh">{{ kt.t("refresh") }}</ActionButton>
        </template>
        <p v-if="!models.length" class="kt-text-body agy-empty" data-test="no-models">{{ checking ? kt.t("checking") : kt.t("noModels") }}</p>
        <SettingsRow v-for="model in models" :key="model.id" :title="model.name || model.id" :hint="modelHint(model)" inline data-test="model">
          <ElTag v-if="model.id === status?.default_model" size="small" effect="plain" type="success" data-test="default-model">{{ kt.t("currentDefault") }}</ElTag>
        </SettingsRow>
      </SettingsGroup>

      <SettingsGroup :title="kt.t('defaultsTitle')" :description="kt.t('defaultsHint')">
        <SettingsRow :title="kt.t('promptMode')" :hint="kt.t('promptModeHint')">
          <ElSelect v-model="form.system_prompt_mode" size="small" style="width: 10rem" :empty-values="[null, undefined]" data-test="system_prompt_mode" :disabled="!state.can_edit">
            <ElOption value="" :label="kt.t('builtinDefault', { value: 'append' })" />
            <ElOption v-for="mode in promptModes" :key="mode" :value="mode" :label="mode" />
          </ElSelect>
        </SettingsRow>
        <SettingsRow :title="kt.t('approvalTimeout')" :hint="kt.t('approvalTimeoutHint')">
          <ElInput v-model="form.approval_timeout" size="small" style="width: 10rem" type="number" min="0" step="1" placeholder="600" data-test="approval_timeout" :disabled="!state.can_edit" />
        </SettingsRow>
        <SettingsRow :title="kt.t('telemetry')" :hint="kt.t('telemetryHint')">
          <ElSelect v-model="form.disable_telemetry" size="small" style="width: 10rem" :empty-values="[null, undefined]" data-test="disable_telemetry" :disabled="!state.can_edit">
            <ElOption value="" :label="kt.t('telemetryAsInAgy')" />
            <ElOption value="true" :label="kt.t('telemetryOff')" />
          </ElSelect>
        </SettingsRow>
        <SettingsRow :title="kt.t('skipPermissions')" :hint="kt.t('skipPermissionsHint')">
          <ElSelect v-model="form.skip_permissions" size="small" style="width: 10rem" :empty-values="[null, undefined]" data-test="skip_permissions" :disabled="!state.can_edit">
            <ElOption value="" :label="kt.t('builtinDefault', { value: kt.t('off') })" />
            <ElOption value="true" :label="kt.t('on')" />
            <ElOption value="false" :label="kt.t('off')" />
          </ElSelect>
        </SettingsRow>
        <SettingsRow :title="kt.t('agyPath')" :hint="kt.t('agyPathHint')">
          <ElInput v-model="form.agy_path" size="small" style="width: 20rem; max-width: 100%" placeholder="/usr/local/bin/agy" autocomplete="off" data-test="agy_path" :disabled="!state.can_edit" />
        </SettingsRow>
        <div class="agy-form-actions">
          <span v-if="!state.can_edit" class="kt-text-caption agy-hint" data-test="admin-only">{{ kt.t("adminOnly") }}</span>
          <ActionButton variant="ghost" data-test="revert" :disabled="!dirty" @click="revert">{{ kt.t("revert") }}</ActionButton>
          <ActionButton variant="primary" data-test="save" :disabled="!!busy || !dirty || !state.can_edit" @click="save">{{ kt.t("save") }}</ActionButton>
        </div>
      </SettingsGroup>

      <SettingsGroup>
        <SettingsRow :title="kt.t('dashboardTitle')" :hint="kt.t('dashboardHint')">
          <ActionButton icon="i-carbon-launch" data-test="open-dashboard" @click="openDashboard">{{ kt.t("openDashboard") }}</ActionButton>
        </SettingsRow>
      </SettingsGroup>
    </div>`,
}

export const CreaturesTab = {
  name: "AgyCreaturesTab",
  components: CONTROLS,
  setup() {
    const kt = useExtension()
    const creatures = ref([])
    const creaturesError = ref("")
    const quota = ref(null)
    const quotaError = ref("")
    const checkingQuota = ref(true)
    const homes = ref([])
    const homesError = ref("")
    const loaded = ref(false)
    const busy = ref("")
    let timer = null

    async function loadCreatures() {
      try {
        const response = await kt.api.get("creatures")
        creatures.value = response.data?.creatures || []
        creaturesError.value = ""
      } catch (error) {
        creaturesError.value = errorMessage(error)
      }
    }

    async function loadQuota(force = false) {
      checkingQuota.value = true
      try {
        const response = await kt.api.get(
          "quota",
          force ? { params: { refresh: true } } : undefined,
        )
        quota.value = response.data || null
        quotaError.value = ""
      } catch (error) {
        if (error?.response?.status === 404) {
          quota.value = null
          quotaError.value = ""
          return
        }
        quotaError.value = errorMessage(error)
      } finally {
        checkingQuota.value = false
      }
    }

    async function loadHomes() {
      try {
        const response = await kt.api.get("homes")
        homes.value = response.data?.homes || []
        homesError.value = ""
      } catch (error) {
        homes.value = []
        homesError.value =
          error?.response?.status === 403 ? kt.t("homesAdminOnly") : errorMessage(error)
      }
    }

    async function refresh() {
      busy.value = "refresh"
      try {
        await Promise.all([loadCreatures(), loadHomes()])
      } finally {
        loaded.value = true
        busy.value = ""
      }
    }

    async function open(row) {
      try {
        await openChat({ sessionId: row.graph_id, creatureId: row.creature_id })
      } catch (error) {
        notify(errorMessage(error), "error")
      }
    }

    async function remove(home) {
      const question = kt.t("removeConfirm", { name: home.name, size: formatBytes(home.size) })
      if (!(await confirm(question))) return
      busy.value = home.name
      try {
        await kt.api.delete(`homes/${encodeURIComponent(home.name)}`)
        notify(kt.t("removed", { name: home.name }), "success")
      } catch (error) {
        notify(errorMessage(error), "error")
      } finally {
        busy.value = ""
      }
      await loadHomes()
    }

    const totalSize = computed(() => homes.value.reduce((sum, h) => sum + (h.size || 0), 0))
    const orphaned = computed(() => homes.value.filter((h) => h.session === "missing" && !h.in_use))
    const rowTokens = (usage) => tokensText(usage, (k, p) => kt.t(k, p))

    onMounted(() => {
      refresh()
      loadQuota()
      timer = setInterval(loadCreatures, POLL_MS)
    })
    onBeforeUnmount(() => clearInterval(timer))

    return {
      kt,
      creatures,
      creaturesError,
      quota,
      quotaError,
      homes,
      homesError,
      loaded,
      busy,
      totalSize,
      orphaned,
      refresh: () => {
        refresh()
        loadQuota(true)
      },
      checkingQuota,
      quotaText: computed(() => quotaMessage(quota.value, (k, p) => kt.t(k, p))),
      refreshQuota: () => loadQuota(true),
      open,
      remove,
      activityTone,
      contextText,
      rowTokens,
      formatBytes,
      formatTime,
    }
  },
  template: `
    <div class="kt-v2 agy-page">
      <header class="agy-page-head">
        <div>
          <h2 class="kt-text-title agy-page-title">{{ kt.t("pageTitle") }}</h2>
          <p class="kt-text-body agy-hint">{{ kt.t("pageHint") }}</p>
        </div>
        <ActionButton size="sm" icon="i-carbon-renew" data-test="refresh" :disabled="!!busy || checkingQuota" @click="refresh">{{ kt.t("refresh") }}</ActionButton>
      </header>

      <SettingsGroup v-if="quota || quotaError || checkingQuota" :title="kt.t('quotaTitle')" :description="kt.t('quotaHint')" data-test="quota-section">
        <template #action>
          <div class="agy-group-actions">
            <ElTag v-if="quota?.remaining_credits != null" size="small" effect="plain" data-test="quota-credits">{{ kt.t("quotaCredits", { credits: quota.remaining_credits }) }}</ElTag>
            <ActionButton size="sm" icon="i-carbon-renew" data-test="refresh-quota" :disabled="checkingQuota" @click="refreshQuota">{{ checkingQuota ? kt.t("checking") : kt.t("refresh") }}</ActionButton>
          </div>
        </template>
        <p v-if="quotaError" class="kt-text-body agy-empty agy-error" data-test="quota-error">{{ quotaError }}</p>
        <QuotaGroups v-else-if="quota?.groups?.length" :quota="quota" />
        <p v-else-if="!quota" class="kt-text-body agy-empty agy-quota-wait" data-test="quota-wait">{{ kt.t("checking") }}</p>
        <p v-else class="kt-text-body agy-empty" :data-test="quota.error ? 'quota-error' : 'no-quota'">{{ quotaText }}</p>
      </SettingsGroup>

      <SettingsGroup :title="kt.t('runningTitle')">
        <p v-if="creaturesError" class="kt-text-body agy-empty agy-error" data-test="creatures-error">{{ creaturesError }}</p>
        <p v-else-if="loaded && !creatures.length" class="kt-text-body agy-empty" data-test="no-creatures">{{ kt.t("noCreatures") }}</p>
        <SettingsRow v-for="row in creatures" :key="row.creature_id" :title="row.name" :hint="row.session_name || row.graph_id" data-test="creature">
          <template #detail>
            <p class="kt-text-caption agy-hint">{{ kt.t("agySession") }}: <code data-test="agy-session">{{ row.agy_session_id || kt.t("notOpened") }}</code></p>
            <p class="kt-text-caption agy-hint">{{ kt.t("model") }}: <span data-test="model">{{ row.model || "-" }} · {{ row.thought_level || kt.t("agyDefault") }} · {{ row.mode || kt.t("agyDefault") }}</span></p>
            <p class="kt-text-caption agy-hint">{{ kt.t("context") }}: <span data-test="context">{{ contextText(row.usage) || kt.t("noUsage") }}</span></p>
            <p v-if="rowTokens(row.usage)" class="kt-text-caption agy-hint">{{ kt.t("tokens") }}: <span data-test="tokens">{{ rowTokens(row.usage) }}</span></p>
          </template>
          <ElTag size="small" effect="plain" :type="activityTone(row.activity)" data-test="activity">{{ kt.t("activity." + row.activity) }}</ElTag>
          <ActionButton size="sm" icon="i-carbon-chat" data-test="open" @click="open(row)">{{ kt.t("openSession") }}</ActionButton>
        </SettingsRow>
      </SettingsGroup>

      <SettingsGroup :title="kt.t('homesTitle')" :description="kt.t('homesHint')">
        <template #action>
          <span v-if="homes.length" class="kt-text-caption agy-hint" data-test="homes-total">{{ kt.t("homesTotal", { n: homes.length, size: formatBytes(totalSize) }) }}</span>
        </template>
        <p v-if="homesError" class="kt-text-body agy-empty" :class="{ 'agy-error': homesError !== kt.t('homesAdminOnly') }" data-test="homes-error">{{ homesError }}</p>
        <p v-else-if="loaded && !homes.length" class="kt-text-body agy-empty" data-test="no-homes">{{ kt.t("noHomes") }}</p>
        <SettingsRow v-if="orphaned.length" :title="kt.t('orphanedTitle')" :status="kt.t('orphanedHint', { n: orphaned.length })" tone="warn" data-test="orphaned" />
        <SettingsRow v-for="home in homes" :key="home.name" :title="home.name" :hint="formatBytes(home.size) + ' · ' + kt.t('lastUsed', { time: formatTime(home.last_used) })" data-test="home">
          <template #detail>
            <p v-if="home.store" class="kt-text-caption agy-hint" data-test="home-store">{{ home.store }}</p>
          </template>
          <ElTag v-if="home.in_use" size="small" effect="plain" type="success" data-test="in-use">{{ kt.t("inUse") }}</ElTag>
          <ElTag v-else-if="home.session === 'missing'" size="small" effect="plain" type="danger" data-test="session-missing">{{ kt.t("sessionMissing") }}</ElTag>
          <ElTag v-else-if="home.session === 'unknown'" size="small" effect="plain" type="info" data-test="session-unknown">{{ kt.t("sessionUnknown") }}</ElTag>
          <ActionButton size="sm" icon="i-carbon-trash-can" data-test="remove" :disabled="home.in_use || !!busy" @click="remove(home)">{{ kt.t("remove") }}</ActionButton>
        </SettingsRow>
      </SettingsGroup>
    </div>`,
}

export const QuotaStatusItem = {
  name: "AgyQuotaStatusItem",
  components: { ActionButton, ElPopover, QuotaGroups },
  setup() {
    const kt = useExtension()
    const session = useSession()
    const creature = useCreature()
    const work = useWorkContext()
    const rows = ref([])
    const quota = ref(null)
    const quotaError = ref("")
    const busy = ref(false)
    let timer = null
    // When agy answered last, when it is asked next, and whether that came while nobody looked.
    let answered = 0
    let next = null
    let overdue = false
    let unmounted = false

    const sessionCreatures = computed(() => {
      const sid = session.value?.id
      if (!sid) return rows.value
      return rows.value.filter((row) => row.graph_id === sid)
    })

    const focusedRow = computed(() => {
      const target = creature.value?.name
      if (target) {
        return (
          sessionCreatures.value.find((row) => row.name === target || row.creature_id === target) ||
          (target === "root" ? sessionCreatures.value[0] || null : null)
        )
      }
      return sessionCreatures.value[0] || null
    })

    const creatureIsAgy = computed(() =>
      String(creature.value?.model || "")
        .toLowerCase()
        .startsWith("agy/"),
    )

    const hasAgy = computed(() => Boolean(sessionCreatures.value.length || creatureIsAgy.value))

    const activeModel = computed(() =>
      creatureIsAgy.value
        ? creature.value.model
        : focusedRow.value?.model ||
          sessionCreatures.value[0]?.model ||
          creature.value?.model ||
          "",
    )
    const summary = computed(() => quotaSummary(quota.value, activeModel.value))
    const focusedContext = computed(() => contextText(focusedRow.value?.usage))
    const focusedTokens = computed(() => tokensText(focusedRow.value?.usage, (k, p) => kt.t(k, p)))

    async function loadCreatures() {
      try {
        const response = await kt.api.get("creatures")
        rows.value = response.data?.creatures || []
      } catch {
        rows.value = []
      }
    }

    async function loadQuota(force = false) {
      if (!hasAgy.value || busy.value) return
      busy.value = true
      overdue = false
      try {
        const response = await kt.api.get(
          "quota",
          force ? { params: { refresh: true } } : undefined,
        )
        quota.value = response.data || null
        quotaError.value = ""
      } catch (error) {
        quotaError.value = errorMessage(error)
      } finally {
        busy.value = false
        answered = Date.now()
        askAfter(QUOTA_POLL_MS)
      }
    }

    /** Ask once `gap` has passed since the last answer; a page nobody sees waits until it is seen. */
    function askAfter(gap) {
      clearTimeout(next)
      if (unmounted) return
      next = setTimeout(
        () => {
          if (document.hidden) overdue = true
          else loadQuota()
        },
        Math.max(0, answered + gap - Date.now()),
      )
    }

    function whenSeen() {
      if (!document.hidden && overdue) loadQuota()
    }

    function opened() {
      loadCreatures()
      if (Date.now() - answered > QUOTA_GAP_MS) loadQuota()
    }

    watch(hasAgy, (present) => present && !quota.value && loadQuota(), { immediate: true })
    watch(() => session.value?.id, loadCreatures)

    // The work context follows the tab in front, which may show another session.
    const completed = computed(() => {
      const { sessionId, completed: count } = work.value || {}
      return sessionId && sessionId !== session.value?.id ? null : (count ?? null)
    })
    let baseline = null
    watch(
      completed,
      (count) => {
        if (baseline != null && count > baseline && hasAgy.value) {
          loadCreatures()
          askAfter(QUOTA_GAP_MS)
        }
        baseline = count
      },
      { immediate: true },
    )

    onMounted(() => {
      loadCreatures()
      timer = setInterval(() => document.hidden || loadCreatures(), QUOTA_GAP_MS)
      document.addEventListener("visibilitychange", whenSeen)
    })
    onBeforeUnmount(() => {
      unmounted = true
      clearInterval(timer)
      clearTimeout(next)
      document.removeEventListener("visibilitychange", whenSeen)
    })

    const pillTitle = computed(() => {
      const left = (summary.value?.buckets || []).map((bucket) => {
        const pct = bucketPercent(bucket)
        const amount = bucket.remaining_amount
        const value =
          pct != null
            ? kt.t("quotaRemaining", { pct })
            : amount == null
              ? kt.t("quotaUnavailable")
              : kt.t("quotaAmountRemaining", { amount })
        return `${bucketName(bucket, (k, p) => kt.t(k, p))}: ${value}`
      })
      return left.length ? [summary.value.group, ...left].join("\n") : kt.t("quotaTitle")
    })

    return {
      kt,
      hasAgy,
      quota,
      quotaError,
      busy,
      focusedRow,
      focusedContext,
      focusedTokens,
      summary,
      pillTitle,
      quotaText: computed(() => quotaMessage(quota.value, (k, p) => kt.t(k, p))),
      opened,
      refresh: () => {
        loadCreatures()
        loadQuota(true)
      },
      openDashboard: () => kt.openTab("creatures"),
    }
  },
  template: `
    <ElPopover v-if="hasAgy" trigger="click" :width="340" placement="bottom-end" @show="opened">
      <template #reference>
        <button type="button" class="agy-status-pill" :title="pillTitle" data-test="status-pill">
          <span class="agy-status-dot" :data-tone="summary?.tone || 'muted'" data-test="status-dot" />
          <span class="agy-status-text" data-test="status-text">{{ kt.t("statusQuotaLabel") }} {{ summary?.text || "—" }}</span>
        </button>
      </template>
      <div class="kt-v2 agy-popover" data-test="status-popover">
        <div class="agy-popover-head">
          <span class="agy-popover-title">{{ kt.t("quotaTitle") }}</span>
          <div class="agy-group-actions">
            <ActionButton size="sm" variant="ghost" icon="i-carbon-renew" data-test="status-refresh" :disabled="busy" @click="refresh">{{ kt.t("refresh") }}</ActionButton>
            <ActionButton size="sm" variant="ghost" icon="i-carbon-launch" data-test="status-open" @click="openDashboard">{{ kt.t("openDashboard") }}</ActionButton>
          </div>
        </div>
        <div v-if="focusedRow" class="agy-popover-creature" data-test="status-creature">
          <p class="kt-text-caption"><strong>{{ focusedRow.name }}</strong> · {{ focusedRow.model || "-" }}</p>
          <p v-if="focusedContext" class="kt-text-caption agy-hint">{{ kt.t("context") }}: {{ focusedContext }}</p>
          <p v-if="focusedTokens" class="kt-text-caption agy-hint">{{ kt.t("tokens") }}: {{ focusedTokens }}</p>
        </div>
        <p v-if="quotaError" class="kt-text-caption agy-error" data-test="status-error">{{ quotaError }}</p>
        <QuotaGroups v-else-if="quota?.groups?.length" :quota="quota" compact />
        <p v-else class="kt-text-caption agy-hint" :data-test="quota?.error ? 'status-error' : 'status-empty'">{{ busy && !quota ? kt.t("checking") : quotaText }}</p>
      </div>
    </ElPopover>`,
}

export default defineExtension((kt) => {
  kt.registerSettingsSection("agy", SettingsSection)
  kt.registerTab("creatures", CreaturesTab)
  kt.registerStatusItem("quota", QuotaStatusItem)
})
