export function createOALogin({ api, open, setBusy, setError, authenticated, now = Date.now,
  schedule = setTimeout, unschedule = clearTimeout }) {
  let generation = 0, timer, state = '', controller
  function cancel() {
    generation++; unschedule(timer); controller?.abort(); setBusy(false)
    const previous = state; state = ''
    if (previous) void api.delete('/desktop/auth/pending', { params: { state: previous }, silent: true }).catch(() => {})
  }
  async function start() {
    cancel(); const version = generation; controller = new AbortController()
    const options = { signal: controller.signal, silent: true }
    const current = () => generation === version
    setBusy(true); setError('')
    try {
      const response = await api.post('/desktop/auth/start', null, options)
      if (!current()) return
      state = response.state
      if (!state || !response.url) throw new Error('授权地址无效')
      open(response.url)
      const deadline = now() + 180000
      async function poll() {
        if (!current()) return
        try {
          if (now() >= deadline) throw new Error('授权等待超时，请重新登录')
          const result = await api.get('/desktop/auth/poll', { ...options, params: { state } })
          if (!current()) return
          if (result.status === 'pending') { timer = schedule(poll, 1500); return }
          if (result.status !== 'ok' || !result.token) throw new Error(result.error || '飞书授权失败')
          state = ''; setBusy(false); await authenticated(result)
        } catch (error) {
          if (!current()) return
          cancel(); setError(error.response?.data?.detail || error.message || '无法完成飞书登录')
        }
      }
      timer = schedule(poll, 1500)
    } catch (error) {
      if (!current()) return
      cancel(); setError(error.response?.data?.detail || error.message || '无法启动飞书登录')
    }
  }
  return { start, cancel }
}
