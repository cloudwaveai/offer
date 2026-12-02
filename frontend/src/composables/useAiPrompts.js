import { computed, onMounted, reactive } from 'vue'
import { useLatestRequest } from './useLatestRequest'
import { useSettingsPagination } from './useSettingsPagination'

const empty = () => ({ name: '', scene: '', content: '' })
export function useAiPrompts(api) {
  const state = reactive({ items: [], bindings: {}, scenes: {}, loading: false, saving: false,
    open: false, editing: null, form: empty(), error: '' })
  const request = useLatestRequest()
  const pagination = useSettingsPagination('offer.prompts.size', () => load())
  const scenes = computed(() => ({ ...state.scenes,
    ...Object.fromEntries(state.items.filter(item => !Object.hasOwn(state.scenes, item.scene)).map(item => [item.scene, item.scene])) }))
  async function load() {
    state.loading = true; state.error = ''
    try {
      await request(options => api.get('/desktop/ai-prompts', { ...options, params: { page: pagination.state.page, page_size: pagination.state.size } }), data => {
        state.items = data.items; state.bindings = data.bindings; state.scenes = data.scenes
        pagination.apply(data)
      }, () => { state.loading = false })
    } catch { state.items = []; state.error = '提示词读取失败，请刷新重试' }
  }
  function edit(item = null) {
    state.editing = item?.id || null
    state.form = item ? { name: item.name, scene: item.scene, content: item.content } : empty()
    state.error = ''; state.open = true
  }
  async function save() {
    if (state.saving) return false
    const form = Object.fromEntries(Object.entries(state.form).map(([key, value]) => [key, value.trim()]))
    if (!form.name || !form.scene || !form.content) { state.error = '请填写名称、场景和提示词'; return false }
    state.saving = true; state.error = ''
    try {
      const path = '/desktop/ai-prompts' + (state.editing ? `/${state.editing}` : '')
      await api[state.editing ? 'put' : 'post'](path, form)
      state.open = false; await load(); return true
    } catch { state.error = '提示词保存失败，原配置仍保留'; return false }
    finally { state.saving = false }
  }
  async function bind(item) {
    if (state.saving || state.bindings[item.scene] === item.id) return
    state.saving = true
    try {
      await api.put(`/desktop/ai-prompts/bindings/${encodeURIComponent(item.scene)}`, { prompt_id: item.id })
      await load()
    } catch { state.error = '场景设置失败，请重试' }
    finally { state.saving = false }
  }
  async function remove(item) {
    if (state.saving) return
    state.saving = true
    try { await api.delete(`/desktop/ai-prompts/${item.id}`); await load() }
    catch { state.error = '提示词删除失败，原配置仍保留' }
    finally { state.saving = false }
  }
  onMounted(load)
  return { state, pagination, scenes, load, edit, save, bind, remove }
}
