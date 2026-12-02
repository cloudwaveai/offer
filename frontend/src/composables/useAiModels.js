import { computed, onMounted, reactive } from 'vue'
import { useLatestRequest } from './useLatestRequest'
import { useSettingsPagination } from './useSettingsPagination'

export const MODEL_FIELDS = [
  { key: 'name', label: '名称' },
  { key: 'protocol', label: '接口格式', options: [{ label: 'OpenAI', value: 'openai' }, { label: 'Anthropic', value: 'anthropic' }] },
  { key: 'base_url', label: '服务地址' },
  { key: 'model', label: '模型' },
  { key: 'api_key', label: 'API 密钥', secret: true },
  { key: 'max_tokens', label: '最大输出 Token', allowCreate: true, options: [
    { label: '128K', value: '128000' }, { label: '256K', value: '256000' },
    { label: '512K', value: '512000' }, { label: '1M', value: '1000000' },
  ] },
  { key: 'timeout', label: '请求超时（秒）', inputType: 'number' },
]
const blank = () => ({ name: '', protocol: 'openai', base_url: '', model: '', api_key: '', max_tokens: '', timeout: '', enabled: true, clear_key: false })
const base = '/desktop/ai-models'

function officialDeepSeek(address) {
  try {
    const url = new URL(address)
    return url.origin === 'https://api.deepseek.com' && !url.username && !url.password && !url.search && !url.hash
  }
  catch { return false }
}

function modelFields(form) {
  if (!officialDeepSeek(form.base_url)) return MODEL_FIELDS
  return MODEL_FIELDS.map(field => field.key === 'model' ? { ...field, allowCreate: true, options: [
    { label: 'deepseek-flash', value: 'deepseek-flash' }, { label: 'deepseek-v4-pro', value: 'deepseek-v4-pro' },
  ] } : field.key === 'max_tokens' ? { ...field, options: [
    { label: '128K', value: '128000' }, { label: '256K', value: '256000' }, { label: '384K', value: '393216' },
  ] } : field)
}

function optionalInteger(value, limit) {
  if (value === '' || value == null) return null
  if (!/^\d+$/.test(String(value)) || Number(value) < 1 || Number(value) > limit) throw new Error('range')
  return Number(value)
}

export function useAiModels(api) {
  const state = reactive({ items: [], loading: false, saving: false, open: false, editing: null,
    form: blank(), keySet: false, error: '' })
  const request = useLatestRequest()
  const pagination = useSettingsPagination('offer.models.size', () => load())
  const fieldsForForm = computed(() => modelFields(state.form))
  async function load() {
    state.loading = true; state.error = ''
    try {
      await request(options => api.get(base, { ...options, params: { page: pagination.state.page, page_size: pagination.state.size } }), data => {
        state.items = data.items; pagination.apply(data)
      }, () => { state.loading = false })
    } catch { state.items = []; state.error = '模型配置读取失败，请刷新重试' }
  }
  function edit(item = null) {
    if (state.saving) return
    state.editing = item?.id || null
    state.form = item ? { ...blank(), name: item.name, protocol: item.protocol, base_url: item.base_url,
      model: item.model, max_tokens: String(item.max_tokens ?? ''), timeout: String(item.timeout ?? ''), enabled: item.enabled } : blank()
    state.keySet = !!item?.key_set; state.error = ''; state.open = true
  }
  function addDeepSeek() {
    if (state.saving) return
    edit()
    Object.assign(state.form, { name: 'DeepSeek官方', protocol: 'openai', base_url: 'https://api.deepseek.com', model: 'deepseek-flash' })
  }
  async function save() {
    if (state.saving) return false
    let body
    try {
      body = { ...state.form, name: state.form.name.trim(), base_url: state.form.base_url.trim(), model: state.form.model.trim(),
        max_tokens: optionalInteger(state.form.max_tokens, 1000000), timeout: optionalInteger(state.form.timeout, 1800) }
      if (!body.name) throw new Error('name')
    } catch { state.error = '请填写名称，输出和超时须为范围内的正整数或留空'; return false }
    if (officialDeepSeek(body.base_url) && body.max_tokens > 393216) {
      state.error = 'DeepSeek 官方最大输出为 393216 Token（384K）'; return false
    }
    state.saving = true; state.error = ''
    try {
      const path = base + (state.editing ? `/${state.editing}` : '')
      await api[state.editing ? 'put' : 'post'](path, body)
      state.form.api_key = ''; state.open = false; await load(); return true
    } catch { state.error = '模型配置保存失败，原配置仍保留'; return false }
    finally { state.saving = false }
  }
  async function activate(item) {
    if (state.saving) return
    state.saving = true; state.error = ''
    try { await api.post(`${base}/${item.id}/activate`); await load() }
    catch { state.error = '切换模型失败，请检查配置后重试' }
    finally { state.saving = false }
  }
  async function remove(item) {
    if (state.saving) return
    state.saving = true; state.error = ''
    try { await api.delete(`${base}/${item.id}`); await load() }
    catch { state.error = '模型删除失败，原配置仍保留' }
    finally { state.saving = false }
  }
  onMounted(load)
  return { state, pagination, fieldsForForm, load, edit, addDeepSeek, save, activate, remove }
}
