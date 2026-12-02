import { createApp } from 'vue'
import { ElLoading } from 'element-plus'
import 'element-plus/dist/index.css'
// 主题覆盖必须在 element-plus 默认样式之后引入才能生效
import './styles/tokens.css'
import './styles/element-override.css'
import './styles/base.css'
import './styles/set-row.css'
import './theme.css'
// 中文语言包:让分页等组件的内置文案(总数/条页/前往)显示中文
import App from './App.vue'
import router from './router'
import { setToken, getToken, clearToken } from './api'
import { authUser, showWorkspace } from './desktop'

async function startApp() {
  const bootstrap = new URLSearchParams(window.location.search).get('desktop_bootstrap')
  if (window.__offerDesktop && bootstrap) {
    try {
      const response = await fetch('/api/desktop/session', {
        method: 'POST', headers: { 'X-Desktop-Token': bootstrap },
      })
      if (response.ok) {
        const result = await response.json()
        if (result.token) setToken(result.token)
      }
    } catch {
      // 会话初始化失败时仍挂载页面，由登录界面处理。
    } finally {
      window.history.replaceState(null, '', window.location.pathname)
    }
  }
  if (window.__offerDesktop && getToken()) {
    try {
      const response = await fetch('/api/desktop/auth/me', { headers: { Authorization: 'Bearer ' + getToken() } })
      if (!response.ok) throw new Error('identity unavailable')
      authUser.value = await response.json()
    } catch { clearToken() }
  }
  const app = createApp(App)
  app.use(router)
  app.use(ElLoading)
  app.mount('#app')
}
startApp()

// token 失效(401)时 axios 会派发此事件,统一跳登录页
window.addEventListener('unauthorized', () => {
  authUser.value = null; showWorkspace()
  if (router.currentRoute.value.path !== '/login') router.replace('/login')
})
