// Cache only the visible pane. Status remains live; mutations and filter changes invalidate data.
export function createMediaLoader(api, now = Date.now) {
  const cache = new Map()
  let generation = 0
  return {
    invalidate() { generation++; cache.clear() },
    async load(platform, view, params, config) {
      const current = generation
      const sources = await api.get('/desktop/media/sources', config)
      const source = sources.items.find(item => item.platform === platform) || {}
      const key = JSON.stringify([platform, params])
      const sourceState = JSON.stringify([source.active_tasks, source.blocked, source.available])
      const prior = cache.get(view)
      const ttl = view === 'tasks' ? 5000 : view === 'plans' ? 30000 : source.active_tasks ? 15000 : 60000
      let data = prior?.key === key && prior.sourceState === sourceState && now() - prior.time < ttl ? prior.data : null
      if (!data) {
        data = await api.get(`/desktop/media/${view}`, { ...config, params: { ...params, platform } })
        if (current === generation && !config.signal?.aborted) cache.set(view, { key, sourceState, data, time: now() })
      }
      return { source, data }
    },
  }
}
