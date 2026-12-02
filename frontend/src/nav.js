import { createRoutePrefetch } from './api/routePrefetch'

// 导航配置:唯一数据源,路由和侧边栏、面包屑都读它。
// 支持任意层级嵌套:一级大类 > 二级平台 > 三级页面(叶子带 path/component)。
// 加平台就在某个大类的 children 里加一项;加页面就往平台的 children 里加叶子。
export const navTree = [
  {
    // 采集中心:独立一级大类,页面内用 tab 分两条采集线(候选人采集 / 企业自动采集),
    // 底层逻辑各自独立。采集实际由本地采集节点(collector/)执行,本页只下发/配置、看进度。
    key: 'collect',
    label: '采集',
    children: [
      { key: 'console', label: '采集', path: '/collect', component: () => import('./views/CollectCenter.vue') },
    ],
  },
  {
    key: 'channel',
    label: '招聘渠道',
    children: [
      {
        key: 'boss',
        label: 'BOSS直聘',
        children: [
          // 采集回传的数据在这里展示
          { key: 'data', label: '候选人', path: '/boss/data', component: () => import('./views/BossData.vue') },
        ],
      },
      // 以后接别的平台,照 BOSS直聘 的结构加一项即可
      // { key: 'lagou', label: '拉勾', children: [ ... ] },
    ],
  },
  {
    // 简历库:与招聘渠道同级的一级大类,绑定飞书拉人员、传 PDF、OCR
    key: 'resume',
    label: '简历库',
    children: [
      { key: 'people', label: '人员', path: '/resume/people', component: () => import('./views/ResumePeople.vue') },
      { key: 'inbox', label: '简历匹配', path: '/resume/inbox', component: () => import('./views/ResumeInbox.vue') },
    ],
  },
  {
    // 企业监控:盯特定企业(可分职位类型)的在招岗位变动。独立一级大类,
    // 数据由企业线采集节点(collector/company_collect)按关注列表逐个拉取回传。
    key: 'company',
    label: '企业监控',
    children: [
      { key: 'watch', label: '关注企业', path: '/company/watch', component: () => import('./views/CompanyWatch.vue') },
      // 岗位:看某企业实际在招岗位的完整信息(从关注企业「看岗位」跳转,带 brand 参数)
      { key: 'jobs', label: '岗位', path: '/company/jobs', component: () => import('./views/CompanyJobs.vue') },
      // 自动采集已并入「采集中心」页面的 tab,菜单项移除(CompanySchedule.vue 仍被 CollectCenter 复用)
      // 变动文档:列出所有历史周的岗位变动飞书文档(只读展示链接)
      { key: 'docs', label: '变动文档', path: '/company/docs', component: () => import('./views/CompanyDocs.vue') },
    ],
  },
]

if (window.__offerDesktop) {
  navTree.push({ key: 'media', label: '内容数据', children: [
    ...[['douyin', '抖音'], ['weibo', '微博'], ['toutiao', '今日头条'], ['baidu', '百度搜索']].map(([key, label]) => ({
      key: `media-${key}`, label, path: `/media/${key}`, component: () => import('./views/MediaWorkspace.vue'),
    })),
  ] })
  navTree.push({ key: 'opinion', label: '舆情数据', children: [
    ...[['douyin', '抖音'], ['weibo', '微博'], ['toutiao', '今日头条'], ['baidu', '百度搜索']].map(([key, label]) => ({
      key: `opinion-${key}`, label, path: `/opinion/${key}`, component: () => import('./views/MediaData.vue'),
    })),
  ] })
  navTree.push({ key: 'desktop', label: '软件设置', children: [
    { key: 'desktopSettings', label: '服务设置', path: '/settings',
      component: () => import('./views/DesktopSettings.vue') },
  ] })
}

// 扁平化出所有叶子(带 path 的节点),供路由注册
export function leafRoutes(nodes = navTree) {
  const out = []
  for (const n of nodes) {
    if (n.path) out.push(n)
    if (n.children) out.push(...leafRoutes(n.children))
  }
  return out
}

// Sidebar workspaces reuse the original route entries and lazy page components.
const dataPages = leafRoutes()
export const workspaceGroups = [
  { key: 'talent', label: '人才管理', members: ['data', 'people', 'inbox'] },
  { key: 'company', label: '企业监控', members: ['watch', 'jobs', 'docs'] },
  ...(window.__offerDesktop ? [{ key: 'opinion', label: '舆情数据',
    members: ['opinion-douyin', 'opinion-weibo', 'opinion-toutiao', 'opinion-baidu'] }] : []),
].map(group => {
  const pages = group.members.map(key => dataPages.find(page => page.key === key))
  return { key: group.key, label: group.label, path: pages[0].path, pages }
})

export function workspaceForPath(path) {
  const normalized = path.replace(/\/+$/, '') || '/'
  return workspaceGroups.find(group => group.pages.some(page => page.path === normalized)) || null
}

export function workspaceDestination(group, route) {
  return workspaceForPath(route.path)?.key === group.key ? route.fullPath || route.path : group.path
}

// 默认进入采集首页，兼容原有数据页地址。
export const defaultPath =
  (leafRoutes().find((n) => n.path === '/collect') || leafRoutes()[0]).path

export const prefetchRoute = createRoutePrefetch(leafRoutes())

// 根据当前 path 找到从根到该叶子的节点链,用于面包屑
export function findTrail(path, nodes = navTree, trail = []) {
  for (const n of nodes) {
    const next = [...trail, n]
    if (n.path === path) return next
    if (n.children) {
      const found = findTrail(path, n.children, next)
      if (found) return found
    }
  }
  return null
}
