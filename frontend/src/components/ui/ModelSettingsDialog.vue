<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import {
  getModelSettings,
  saveModelSettings,
  type ModelSettingsView,
} from '../../api/settings'
import { normalizeError } from '../../api/index'

/**
 * 模型设置：用户自己填地址 / 模型 / key。
 *
 * 两件事在这里被刻意分开：
 * 1. **两组配置**（大模型 / 向量化）打的是两个不同的服务，各自独立；只填一半的
 *    后果不对称，所以不能合成一个「API Key」输入框。
 * 2. **已保存的值永远不回显**。输入框留空 = 不改；填了 = 覆盖；点「清除」= 回落到
 *    .env。这样即使浏览器里抓包也拿不到已经存下的 key。
 */
const props = defineProps<{ open: boolean }>()
const emit = defineEmits<{ close: [] }>()

const view = ref<ModelSettingsView | null>(null)
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const saved = ref('')

const form = ref({
  chat_base_url: '',
  chat_model: '',
  chat_api_key: '',
  zhipu_api_key: '',
})

const firstInput = ref<HTMLInputElement | null>(null)

const chatRows = computed(() => [
  {
    key: 'chat_base_url' as const,
    label: '接口地址',
    placeholder: 'https://opencode.ai/zen/go/v1',
    hint: view.value?.fields.chat_base_url?.hint ?? '',
  },
  {
    key: 'chat_model' as const,
    label: '模型名称',
    placeholder: 'deepseek-v4.1-flash',
    hint: view.value?.fields.chat_model?.hint ?? '',
  },
  {
    key: 'chat_api_key' as const,
    label: 'API Key',
    placeholder: 'sk-…',
    hint: view.value?.fields.chat_api_key?.hint ?? '',
    secret: true,
  },
])

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    view.value = await getModelSettings()
  } catch (err) {
    error.value = normalizeError(err).message || '读取模型配置失败'
  } finally {
    loading.value = false
  }
}

function resetDraft(): void {
  form.value = {
    chat_base_url: '',
    chat_model: '',
    chat_api_key: '',
    zhipu_api_key: '',
  }
  saved.value = ''
}

watch(
  () => props.open,
  async (open) => {
    if (!open) {
      resetDraft()
      return
    }
    resetDraft()
    await load()
    await nextTick()
    firstInput.value?.focus()
  },
)

/** 只把真正填了的字段发上去；留空表示「不改这一项」。 */
const patch = computed(() => {
  const body: Record<string, string> = {}
  for (const [key, value] of Object.entries(form.value)) {
    const trimmed = value.trim()
    if (trimmed) {
      body[key] = trimmed
    }
  }
  return body
})

const canSave = computed(() => Object.keys(patch.value).length > 0 && !saving.value)

async function save(): Promise<void> {
  if (!canSave.value) {
    return
  }
  saving.value = true
  error.value = ''
  saved.value = ''
  try {
    view.value = await saveModelSettings(patch.value)
    resetDraft()
    saved.value = '已保存，下一次提问就用新配置'
  } catch (err) {
    error.value = normalizeError(err).message || '保存失败'
  } finally {
    saving.value = false
  }
}

/** 清掉某一项，回落到 .env 里的值。 */
async function clearField(key: keyof typeof form.value): Promise<void> {
  saving.value = true
  error.value = ''
  saved.value = ''
  try {
    view.value = await saveModelSettings({ [key]: '' })
    saved.value = '已清除，回落到 .env'
  } catch (err) {
    error.value = normalizeError(err).message || '清除失败'
  } finally {
    saving.value = false
  }
}

function close(): void {
  emit('close')
}
</script>

<template>
  <div v-if="open" class="settings">
    <div class="settings__backdrop" @click="close" />
    <div class="settings__panel" role="dialog" aria-modal="true" aria-label="模型设置">
      <header class="settings__head">
        <h2 class="settings__title">模型设置</h2>
        <button type="button" class="settings__close" aria-label="关闭" @click="close">×</button>
      </header>

      <p class="settings__intro">
        两条链路各配一套。只填一半时，上传课件能成功但检索不到内容，或者能对话但答案没有依据。
      </p>

      <p v-if="loading" class="settings__state">读取中…</p>
      <p v-else-if="error" class="settings__error" role="alert">{{ error }}</p>

      <template v-else-if="view">
        <section class="settings__group">
          <div class="settings__group-head">
            <h3>大模型</h3>
            <span :class="['settings__badge', view.chat_ready ? 'is-ok' : 'is-missing']">
              {{ view.chat_ready ? '已配置' : '未配置' }}
            </span>
          </div>
          <p class="settings__note">问答、出题、判卷都走这里。</p>
          <label v-for="row in chatRows" :key="row.key" class="settings__row">
            <span class="settings__label">
              {{ row.label }}
              <em v-if="row.hint" class="settings__hint">{{ row.hint }}</em>
            </span>
            <span class="settings__control">
              <input
                ref="firstInput"
                v-model="form[row.key]"
                class="settings__input"
                :type="row.secret ? 'password' : 'text'"
                :placeholder="row.hint || row.placeholder"
                autocomplete="off"
                spellcheck="false"
              />
              <button
                v-if="view.fields[row.key]?.source === 'app_settings'"
                type="button"
                class="settings__clear"
                @click="clearField(row.key)"
              >
                清除
              </button>
            </span>
          </label>
        </section>

        <section class="settings__group">
          <div class="settings__group-head">
            <h3>向量化</h3>
            <span :class="['settings__badge', view.embedding_ready ? 'is-ok' : 'is-missing']">
              {{ view.embedding_ready ? '已配置' : '未配置' }}
            </span>
          </div>
          <p class="settings__note">
            把课件切成向量用于检索。目前只支持智谱 embedding-3（2048 维）；换别的模型要重新入库。
          </p>
          <label class="settings__row">
            <span class="settings__label">
              智谱 API Key
              <em v-if="view.fields.zhipu_api_key?.hint" class="settings__hint">
                {{ view.fields.zhipu_api_key.hint }}
              </em>
            </span>
            <span class="settings__control">
              <input
                v-model="form.zhipu_api_key"
                class="settings__input"
                type="password"
                :placeholder="view.fields.zhipu_api_key?.hint || '在智谱控制台创建'"
                autocomplete="off"
                spellcheck="false"
              />
              <button
                v-if="view.fields.zhipu_api_key?.source === 'app_settings'"
                type="button"
                class="settings__clear"
                @click="clearField('zhipu_api_key')"
              >
                清除
              </button>
            </span>
          </label>
        </section>

        <p class="settings__foot-note">
          留空表示不改这一项；点「清除」会删掉界面里存的值，回落到 <code>.env</code>。
        </p>
      </template>

      <footer class="settings__foot">
        <span v-if="saved" class="settings__saved">{{ saved }}</span>
        <button type="button" class="settings__btn" @click="close">关闭</button>
        <button
          type="button"
          class="settings__btn settings__btn--primary"
          :disabled="!canSave"
          @click="save"
        >
          {{ saving ? '保存中…' : '保存' }}
        </button>
      </footer>
    </div>
  </div>
</template>

<style scoped>
.settings {
  position: fixed;
  inset: 0;
  z-index: 60;
  display: grid;
  place-items: center;
}

.settings__backdrop {
  position: absolute;
  inset: 0;
  background-color: rgb(0 0 0 / 38%);
}

.settings__panel {
  position: relative;
  width: min(560px, 92vw);
  max-height: 86vh;
  padding: 18px 20px 14px;
  overflow-y: auto;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
  box-shadow: var(--shadow-overlay);
}

.settings__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.settings__title {
  margin: 0;
  font-size: 16px;
  font-weight: 650;
}

.settings__close {
  padding: 0 6px;
  border: 0;
  background: transparent;
  color: var(--color-text-muted);
  font-size: 20px;
  line-height: 1;
}

.settings__intro,
.settings__foot-note {
  margin: 8px 0 0;
  color: var(--color-text-muted);
  font-size: 12px;
  line-height: 1.6;
}

.settings__group {
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px solid var(--color-border);
}

.settings__group-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.settings__group-head h3 {
  margin: 0;
  font-size: 13.5px;
  font-weight: 620;
}

.settings__badge {
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 11px;
}

.settings__badge.is-ok {
  background-color: var(--color-accent-soft);
  color: var(--color-link);
}

.settings__badge.is-missing {
  background-color: var(--color-surface-2);
  color: var(--color-warning);
}

.settings__note {
  margin: 5px 0 10px;
  color: var(--color-text-muted);
  font-size: 11.5px;
  line-height: 1.5;
}

.settings__row {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-bottom: 10px;
}

.settings__label {
  display: flex;
  align-items: baseline;
  gap: 6px;
  color: var(--color-text-muted);
  font-size: 12px;
}

.settings__hint {
  color: var(--color-text-faint);
  font-size: 11px;
  font-style: normal;
}

.settings__control {
  display: flex;
  gap: 6px;
}

.settings__input {
  flex: 1;
  min-width: 0;
  padding: 7px 9px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-bg);
  color: var(--color-text);
  font-size: 13px;
  outline: none;
}

.settings__input:focus {
  border-color: var(--color-accent);
}

.settings__clear {
  flex: none;
  padding: 0 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-surface-2);
  color: var(--color-text-muted);
  font-size: 12px;
}

.settings__state,
.settings__error {
  margin: 10px 0 0;
  font-size: 13px;
}

.settings__error {
  color: var(--color-danger);
}

.settings__foot {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid var(--color-border);
}

.settings__saved {
  margin-right: auto;
  color: var(--color-link);
  font-size: 12px;
}

.settings__btn {
  padding: 6px 14px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-surface-2);
  color: var(--color-text);
  font-size: 13px;
}

.settings__btn--primary {
  border-color: var(--color-accent);
  background-color: var(--color-accent);
  color: var(--color-on-accent);
  font-weight: 600;
}

.settings__btn:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}
</style>
