import { onMounted, onBeforeUnmount } from 'vue'

// interval=0：首次进入和手动操作时加载；正间隔仅用于认证等必要轮询。
export function usePolling(task, interval = 0, { immediate = true, enabled = () => true } = {}) {
  const automatic = Number.isFinite(interval) && interval > 0
  let timer, controller, stopped = false, running, pending = false, initialFinished = false
  const schedule = () => {
    clearTimeout(timer)
    if (automatic && !stopped && !document.hidden) timer = setTimeout(() => void refresh(), interval)
  }
  const refresh = ({ cancel = false } = {}) => {
    clearTimeout(timer)
    if (stopped) return Promise.resolve()
    if (document.hidden) { pending = true; return Promise.resolve() }
    if (!enabled()) { schedule(); return Promise.resolve() }
    if (running) { pending = true; if (cancel) controller?.abort(); return running }
    pending = false
    controller = new AbortController()
    const currentController = controller
    running = Promise.resolve().then(() => task({ signal: currentController.signal, silent: true })).catch(() => {})
      .finally(() => {
        if (!currentController.signal.aborted) initialFinished = true
        running = null
        if (pending && !stopped) return refresh()
        else schedule()
      })
    return running
  }
  const visibility = () => {
    clearTimeout(timer)
    if (document.hidden) {
      if (running) { pending = true; controller?.abort() }
    } else if (automatic || pending || (immediate && !initialFinished)) void refresh()
  }
  onMounted(() => {
    document.addEventListener('visibilitychange', visibility)
    if (immediate) void refresh()
    else schedule()
  })
  onBeforeUnmount(() => {
    stopped = true; clearTimeout(timer); controller?.abort()
    document.removeEventListener('visibilitychange', visibility)
  })
  return { refresh }
}
