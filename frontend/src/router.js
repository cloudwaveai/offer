// 路由:登录页 + 主框架(Layout)下的各子页面。
// 子页路由由 nav.js 的导航配置自动展开,新增页面无需改这里。
import { createRouter, createWebHistory } from 'vue-router'
import { getToken } from './api'
import { leafRoutes, defaultPath } from './nav'
import Layout from './Layout.vue'
import Login from './Login.vue'
import { installNavigationErrors } from './api/navigationErrors'
import { navigationFailure } from './navigationState'

// 把导航树里的所有叶子页展开成 Layout 的子路由(支持任意层级)
const childRoutes = leafRoutes().map((c) => ({ path: c.path, name: c.key, component: c.component }))

const routes = [
  { path: '/login', name: 'login', component: Login },
  {
    path: '/',
    component: Layout,
    redirect: defaultPath,
    children: childRoutes,
  },
  // 兜底:未匹配的路径回默认页
  { path: '/:pathMatch(.*)*', redirect: defaultPath },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})
installNavigationErrors(router, navigationFailure)

// 全局守卫:未登录只能进 /login;已登录访问 /login 直接进主页
router.beforeEach((to) => {
  const authed = !!getToken()
  if (to.path !== '/login' && !authed) return '/login'
  if (to.path === '/login' && authed) return defaultPath
  return true
})

export default router
