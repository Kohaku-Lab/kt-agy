// kt-agy dashboard UI. Plain ESM: the dashboard supplies `vue` and the SDK.
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue"
import { ElInput, ElOption, ElSelect, ElTag } from "element-plus"
import {
  ActionButton,
  SettingsGroup,
  SettingsRow,
  confirm,
  defineExtension,
  notify,
  openChat,
  useExtension,
  useOwner,
} from "@kohakuterrarium/ui-sdk"

export const POLL_MS = 5000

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

/** Local date and time of a unix timestamp (seconds). */
export function formatTime(ts) {
  if (!ts) return ""
  const d = new Date(ts * 1000)
  const pad = (n) => String(n).padStart(2, "0")
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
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

const CONTROLS = { ActionButton, ElInput, ElOption, ElSelect, ElTag, SettingsGroup, SettingsRow }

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
    const promptModes = computed(() => state.value.choices?.prompt_mode || [])
    const models = computed(() => status.value?.models || [])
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
      if (!s?.version) return { text: s?.found ? s?.error || "" : "", tone: "muted" }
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
      promptModes,
      models,
      form,
      dirty,
      binary,
      version,
      signin,
      modelHint,
      refresh,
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
            <p v-if="signin.login" class="kt-text-caption agy-hint" data-test="login-hint">{{ kt.t("loginHint") }} <code>{{ status?.login_command || "agy acp --login" }}</code></p>
          </template>
        </SettingsRow>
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
            <ElOption value="" :label="kt.t('builtinDefault', { value: kt.t('on') })" />
            <ElOption value="true" :label="kt.t('on')" />
            <ElOption value="false" :label="kt.t('off')" />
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

    onMounted(() => {
      refresh()
      timer = setInterval(loadCreatures, POLL_MS)
    })
    onBeforeUnmount(() => clearInterval(timer))

    return {
      kt,
      creatures,
      creaturesError,
      homes,
      homesError,
      loaded,
      busy,
      totalSize,
      orphaned,
      refresh,
      open,
      remove,
      activityTone,
      contextText,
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
        <ActionButton size="sm" icon="i-carbon-renew" data-test="refresh" :disabled="!!busy" @click="refresh">{{ kt.t("refresh") }}</ActionButton>
      </header>

      <SettingsGroup :title="kt.t('runningTitle')">
        <p v-if="creaturesError" class="kt-text-body agy-empty agy-error" data-test="creatures-error">{{ creaturesError }}</p>
        <p v-else-if="loaded && !creatures.length" class="kt-text-body agy-empty" data-test="no-creatures">{{ kt.t("noCreatures") }}</p>
        <SettingsRow v-for="row in creatures" :key="row.creature_id" :title="row.name" :hint="row.session_name || row.graph_id" data-test="creature">
          <template #detail>
            <p class="kt-text-caption agy-hint">{{ kt.t("agySession") }}: <code data-test="agy-session">{{ row.agy_session_id || kt.t("notOpened") }}</code></p>
            <p class="kt-text-caption agy-hint">{{ kt.t("model") }}: <span data-test="model">{{ row.model || "-" }} · {{ row.thought_level || kt.t("agyDefault") }} · {{ row.mode || kt.t("agyDefault") }}</span></p>
            <p class="kt-text-caption agy-hint">{{ kt.t("context") }}: <span data-test="context">{{ contextText(row.usage) || kt.t("noUsage") }}</span></p>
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

export default defineExtension((kt) => {
  kt.registerSettingsSection("agy", SettingsSection)
  kt.registerTab("creatures", CreaturesTab)
})
