<script setup>
import { ref, computed } from 'vue'
import { useRouter } from 'vue-router'
import { Refresh, Suitcase, User, DataLine } from '@element-plus/icons-vue'
import api from '../api'
import { usePolling } from '../composables/usePolling'
import { selectPlatform } from '../desktop'
import PlatformLogo from './PlatformLogo.vue'
import PlatformSessionStatus from './PlatformSessionStatus.vue'
const router = useRouter()
const platformEntries = [
  { platform: 'douyin', label: '抖音' }, { platform: 'weibo', label: '微博' },
  { platform: 'toutiao', label: '今日头条' }, { platform: 'baidu', label: '百度搜索', requires_login: false },
]
const sources = ref(platformEntries.map(item => ({ ...item }))), boss = ref({}), brands = ref(null), checking = ref(false)
const platformLoading = ref(true), platformError = ref(''), companyError = ref('')
const error = computed(() => [platformError.value, companyError.value].filter(Boolean).join('；'))
const jobs = computed(() => brands.value?.reduce((total, item) => total + Number(item.last_job_count || 0), 0))
async function loadPlatforms(options) {
  platformLoading.value = true
  try {
    const platforms = await api.get('/desktop/platforms', options)
    if (options.signal.aborted) return
    sources.value = platformEntries.map(entry => ({ ...entry, ...platforms.items.find(item => item.platform === entry.platform) }))
    boss.value = platforms.items.find(item => item.platform === 'boss') || {}
    platformError.value = platforms.storage_error ? '平台登录记录保存异常，请检查本地数据目录' : ''
  } catch {
    if (!options.signal.aborted) platformError.value = '平台状态加载失败，请重试'
  } finally {
    if (!options.signal.aborted) platformLoading.value = false
  }
}
async function loadCompanies(options) {
  try {
    const companies = await api.get('/company/brands', options)
    if (options.signal.aborted) return
    brands.value = companies.items
    companyError.value = ''
  } catch {
    if (!options.signal.aborted) companyError.value = '企业统计加载失败，请重试'
  }
}
async function load(options) {
  await Promise.all([loadPlatforms(options), loadCompanies(options)])
}
const { refresh } = usePolling(load, 0)
async function checkSessions() {
  if (checking.value) return
  checking.value = true
  try { await api.post('/desktop/platforms/check'); await refresh() } catch { /* API displays the failure. */ }
  finally { checking.value = false }
}
</script>

<template>
  <div class="set-pane collection-overview">
    <div class="overview-actions"><el-button :icon="Refresh" :loading="checking" circle title="检查已打开平台的登录态" aria-label="检查已打开平台的登录态" @click="checkSessions" /></div>
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <div class="grp platform-list" aria-label="采集平台">
      <div class="row platform-row">
        <button class="platform-entry" title="打开 BOSS直聘" aria-label="打开 BOSS直聘" @click="selectPlatform('boss')"><PlatformLogo platform="boss" /></button>
        <div class="row-main platform-status"><span v-if="platformLoading">加载中…</span><PlatformSessionStatus v-else :login="boss.login" /><span v-if="brands !== null">{{ brands.length }} 家企业 · {{ jobs }} 个岗位</span><span v-if="boss.available === false">本地功能未就绪</span></div>
        <div class="row-ctl platform-actions">
          <el-tooltip content="企业岗位采集" placement="top"><el-button class="btn" :icon="Suitcase" circle aria-label="企业岗位采集" @click="router.push('/collect?tab=company')" /></el-tooltip>
          <el-tooltip content="候选人采集" placement="top"><el-button class="btn" :icon="User" circle aria-label="候选人采集" @click="router.push('/collect?tab=search')" /></el-tooltip>
        </div>
      </div>
      <div v-for="source in sources" :key="source.platform" class="row platform-row">
        <button class="platform-entry" :title="'打开' + source.label" :aria-label="'打开' + source.label" @click="selectPlatform(source.platform)"><PlatformLogo :platform="source.platform" /></button>
        <div class="row-main platform-status">
          <span v-if="platformLoading">加载中…</span><PlatformSessionStatus v-else :login="source.login" :requires-login="source.requires_login" />
          <span v-if="source.blocked">采集已暂停</span>
          <span v-if="source.available === false">本地功能未就绪</span>
        </div>
        <div class="row-ctl platform-actions">
          <el-tooltip :content="source.label + '采集任务与结果'" placement="top"><el-button class="btn" :icon="DataLine" circle :aria-label="source.label + '采集任务与结果'" @click="router.push('/media/' + source.platform)" /></el-tooltip>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.overview-actions { display: flex; justify-content: flex-end; margin-bottom: var(--s-2); }
.platform-list { margin-bottom: 0; }
.platform-row { align-items: center; min-height: 72px; }
.platform-entry { display: grid; place-items: center; flex: 0 0 auto; width: 44px; height: 44px; padding: 0; border: 0; border-radius: var(--r-sm); background: transparent; cursor: pointer; }
.platform-entry:hover { background: var(--c-bg-elevated); }
.platform-status { display: flex; align-items: center; flex-wrap: wrap; gap: var(--s-3); color: var(--c-text-secondary); font-size: var(--t-sm); }
.platform-actions { min-width: 80px; }
.platform-actions .el-button + .el-button { margin-left: 0; }
</style>
