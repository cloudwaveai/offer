import { computed, nextTick, onBeforeUnmount, reactive, watch } from 'vue'
import { useLatestRequest } from './useLatestRequest'

export function useOpinionAnalysis(api, scope = () => ({})) {
  const state = reactive({ busy: false, loading: false, error: '', loaded: false,
    settings: { auto_enabled: false, concurrency: 2, model_ready: false, counts: {}, batches: [] },
    selectedIds: [], backfill: { open: false, mode: 'all', loading: false, preview: null, context: {} } })
  const request = useLatestRequest()
  const previewRequest = useLatestRequest()
  function currentScope() {
    const current = scope(), params = {}
    for (const key of ['platform', 'task_id', 'keyword', 'q', 'recognition']) {
      if (current[key] !== undefined && current[key] !== null && current[key] !== '') params[key] = current[key]
    }
    return params
  }
  const selectionKey = computed(() => JSON.stringify(currentScope()))
  watch(selectionKey, () => {
    state.selectedIds = []; state.backfill.open = false; state.backfill.preview = null
    void previewRequest(async () => null, () => {})
  }, { flush: 'sync' })
  async function loadSettings() {
    state.loading = true; state.error = ''
    try {
      await request(options => api.get('/desktop/media/analysis/settings', options), value => {
        state.settings = value; state.loaded = true
      }, () => { state.loading = false })
    } catch { state.error = '舆情分析设置读取失败，请重试' }
  }
  async function mutate(operation) {
    if (state.busy) return null
    state.busy = true; state.error = ''
    try { return await operation() }
    catch { state.error = 'AI分析操作失败，采集数据仍保留'; return null }
    finally { state.busy = false }
  }
  function setAuto(enabled) {
    return mutate(async () => {
      const result = await api.put('/desktop/media/analysis/settings', { auto_enabled: enabled })
      state.settings = result; return result
    })
  }
  function setConcurrency(concurrency) {
    if (!Number.isInteger(concurrency) || concurrency < 1 || concurrency > 4) return null
    return mutate(async () => {
      const result = await api.put('/desktop/media/analysis/settings', { concurrency })
      state.settings = result; return result
    })
  }
  const canSelect = row => !row.ai_analysis?.has_completed && !['done', 'pending', 'running'].includes(row.ai_analysis?.status)
  function setSelection(rows) { state.selectedIds = [...new Set(rows.filter(canSelect).map(row => row.id))] }
  function bindSelection(table, rows, active = () => true) {
    let revision = 0
    const stop = watch([table, () => rows().map(row => [row.id, canSelect(row)]),
      () => state.selectedIds, selectionKey, active], async () => {
      const stamp = ++revision, instance = table.value, scope = selectionKey.value
      if (!instance || !active()) return
      await nextTick()
      if (stamp !== revision || instance !== table.value || scope !== selectionKey.value || !active()) return
      const visible = rows(), blocked = new Set(visible.filter(row => !canSelect(row)).map(row => row.id))
      const remaining = state.selectedIds.filter(id => !blocked.has(id))
      if (remaining.length !== state.selectedIds.length) { state.selectedIds = remaining; return }
      const selected = new Set(state.selectedIds)
      instance.clearSelection()
      for (const row of visible) if (selected.has(row.id) && canSelect(row)) instance.toggleRowSelection(row, true, false)
    }, { immediate: true, flush: 'post' })
    onBeforeUnmount(() => { revision++; stop() })
    function onSelect(selection) {
      if (!active()) return
      const visible = new Set(rows().map(row => row.id))
      const retained = state.selectedIds.filter(id => !visible.has(id))
      const selected = selection.filter(row => visible.has(row.id) && canSelect(row)).map(row => row.id)
      state.selectedIds = [...new Set([...retained, ...selected])]
    }
    return { onSelect }
  }
  async function previewBackfill(mode = state.backfill.mode) {
    state.backfill.mode = mode; state.backfill.preview = null; state.backfill.loading = true; state.error = ''
    const params = { ...state.backfill.context }
    if (mode === 'selected') params.post_ids = [...state.selectedIds]
    try {
      await previewRequest(options => api.post('/desktop/media/analysis/backfill/preview', params, options),
        value => { state.backfill.preview = value }, () => { state.backfill.loading = false })
    } catch { state.error = '判定范围读取失败，请重新选择' }
  }
  function openBackfill() {
    if (state.busy) return
    state.backfill.context = currentScope(); state.backfill.open = true
    return previewBackfill(state.selectedIds.length ? 'selected' : 'all')
  }
  async function submitBackfill() {
    if (!state.backfill.open || state.backfill.loading || !state.backfill.preview?.total) return null
    const preview = state.backfill.preview
    const result = await mutate(() => api.post('/desktop/media/analysis/backfill', { ...preview.scope, max_id: preview.max_id }))
    if (result) state.backfill.open = false
    return result
  }
  function analyse(postId, taskId) {
    return mutate(() => api.post(`/desktop/media/analysis/posts/${postId}`,
      { force: true, ...(taskId ? { task_id: taskId } : {}) }))
  }
  return { state, selectionKey, loadSettings, setAuto, setConcurrency, analyse,
    canSelect, setSelection, bindSelection, openBackfill, previewBackfill, submitBackfill }
}
