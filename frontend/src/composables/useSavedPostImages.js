import { reactive, watch, onBeforeUnmount } from 'vue'

const assetId = /^[0-9a-f]{64}\.(png|jpg|gif|webp|avif)$/

export function useSavedPostImages(postId, media, api, urls = URL, taskId = { value: null }) {
  const state = reactive({ items: [], loading: false, error: '' })
  let controller, sequence = 0, disposed = false
  function release() {
    controller?.abort()
    for (const item of state.items) if (item.url) urls.revokeObjectURL(item.url)
    state.items = []
  }
  async function load() {
    release()
    const current = ++sequence, post = postId.value
    const request = controller = new AbortController()
    state.error = ''; state.loading = false
    if (disposed || !Number.isSafeInteger(post) || post < 1) return
    state.items = (Array.isArray(media.value) ? media.value : []).filter(item => ['image', 'video_preview'].includes(item?.kind)).slice(0, 19).map(item => ({ ...item, url: '' }))
    const items = state.items.filter(item => item.status === 'saved' && assetId.test(item.asset_id || ''))
    state.loading = items.length > 0
    let next = 0, failed = 0
    const worker = async () => {
      while (next < items.length && !request.signal.aborted) {
        const item = items[next++]
        try {
          const blob = await api.get(`/desktop/media/posts/${post}/assets/${item.asset_id}`,
            { responseType: 'blob', signal: request.signal, silent: true, params: { task_id: taskId.value || undefined } })
          if (current === sequence && !request.signal.aborted && !disposed) item.url = urls.createObjectURL(blob)
        } catch { if (!request.signal.aborted) failed++ }
      }
    }
    await Promise.all(Array.from({ length: Math.min(3, items.length) }, worker))
    if (current === sequence && !disposed) {
      state.loading = false
      if (failed) state.error = `${failed} 张本地图片无法读取`
    }
  }
  watch([postId, media, () => taskId.value], () => void load(), { immediate: true })
  onBeforeUnmount(() => { disposed = true; sequence++; release() })
  return { state, reload: load }
}
