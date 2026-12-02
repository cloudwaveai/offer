import { reactive, ref } from 'vue'

export const desktopState = reactive({ active: 'manage', bossRole: 'company', ready: false, canBack: false, collecting: false, searching: false, status: '' })
export const authUser = ref(null)
export const platformLabels = { company: 'BOSS', recruit: 'BOSS', douyin: '抖音', weibo: '微博', toutiao: '今日头条', baidu: '百度搜索' }
export const selectPlatform = role => window.offerDesktop?.select(role)
export const showWorkspace = () => selectPlatform('manage')

export function returnToCollection(router) {
  showWorkspace()
  return router.push('/collect')
}
