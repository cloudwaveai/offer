import { computed, reactive } from 'vue'

export const SETTINGS_PAGE_SIZES = [5, 10, 20]

export function useSettingsPagination(key, reload, storage = globalThis.localStorage) {
  let size = 5
  try { const saved = Number(storage?.getItem(key)); if (SETTINGS_PAGE_SIZES.includes(saved)) size = saved } catch { /* This session still works without local storage. */ }
  const state = reactive({ page: 1, size, total: 0 })
  const pages = computed(() => Math.max(1, Math.ceil(state.total / state.size)))
  function apply(data) {
    state.total = data.total
    state.page = data.page
  }
  async function go(page) {
    state.page = Math.min(Math.max(1, page), pages.value)
    await reload()
  }
  async function onSize(value) {
    if (!SETTINGS_PAGE_SIZES.includes(value)) return
    state.size = value; state.page = 1
    try { storage?.setItem(key, String(value)) } catch { /* Keep the selection in memory. */ }
    await reload()
  }
  return { state, pages, apply, go, onSize }
}
