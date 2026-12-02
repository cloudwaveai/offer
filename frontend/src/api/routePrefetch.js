// Warm only the selected page's existing dynamic import; failures never block navigation.
export function createRoutePrefetch(routes) {
  const loaders = new Map(routes.map(route => [route.path, route.component]))
  const pending = new Map()
  return path => {
    const load = loaders.get(path)
    if (typeof load !== 'function') return Promise.resolve(false)
    if (!pending.has(path)) {
      pending.set(path, Promise.resolve().then(load).then(() => true, () => {
        pending.delete(path)
        return false
      }))
    }
    return pending.get(path)
  }
}
