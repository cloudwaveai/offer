// Failed page imports remain visible and recoverable without automatic reload loops.
export function installNavigationErrors(router, state) {
  router.onError((_error, target) => {
    state.target = target?.fullPath || '/'
    state.message = '页面加载失败，请重新加载界面'
  })
  router.afterEach((_to, _from, failure) => {
    if (!failure) { state.message = ''; state.target = '' }
  })
}

export function reloadNavigation(state, location) {
  const target = state.target || ''
  const path = /^\/(?!\/)/.test(target) && !/[\\\u0000-\u001f\u007f]/.test(target) ? target : '/'
  location.replace(path)
}
