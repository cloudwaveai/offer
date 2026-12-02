import { onBeforeUnmount } from 'vue'

// 筛选或分页切换时取消旧请求，避免旧响应覆盖当前筛选结果。
export function useLatestRequest() {
  let controller, sequence = 0
  onBeforeUnmount(() => { sequence++; controller?.abort() })
  return async (request, apply, finish) => {
    controller?.abort()
    controller = new AbortController()
    const signal = controller.signal
    const current = ++sequence
    try {
      const result = await request({ signal })
      if (current === sequence) apply(result)
    } catch (error) {
      if (!signal.aborted) throw error
    } finally {
      if (current === sequence) finish?.()
    }
  }
}
