<script setup>
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { Back, Refresh, DataLine } from '@element-plus/icons-vue'
import { desktopState, selectPlatform, showWorkspace, returnToCollection } from '../desktop'
import PlatformLogo from './PlatformLogo.vue'
const router = useRouter()
const external = computed(() => window.__offerDesktop && desktopState.active !== 'manage')
const isBoss = computed(() => ['company', 'recruit'].includes(desktopState.active))
const role = computed({ get: () => desktopState.bossRole, set: value => selectPlatform(value) })
const back = () => window.offerDesktop?.back()
const reload = () => window.offerDesktop?.reload()
function records() {
  const path = isBoss.value ? (desktopState.bossRole === 'company' ? '/company/jobs' : '/boss/data') : '/media/' + desktopState.active
  showWorkspace(); router.push(path)
}
</script>

<template>
  <div class="topbar-inner">
    <el-button text :icon="Back" @click="returnToCollection(router)">返回采集</el-button>
    <PlatformLogo :platform="desktopState.active" />
    <el-segmented v-if="external && isBoss" v-model="role" :options="[{ label: '求职', value: 'company' }, { label: '招聘', value: 'recruit' }]" aria-label="BOSS 端切换" />
    <span class="page-status" role="status">{{ desktopState.searching ? '正在搜索' : desktopState.collecting ? '采集中，页面已锁定' : desktopState.status }}</span>
    <template v-if="external">
      <button class="nav-btn" aria-label="采集数据" title="采集数据" @click="records"><el-icon><DataLine /></el-icon></button>
      <button class="nav-btn" :disabled="!desktopState.canBack" aria-label="网页后退" title="网页后退" @click="back"><el-icon><Back /></el-icon></button>
      <button class="nav-btn" :disabled="desktopState.collecting" aria-label="刷新" title="刷新" @click="reload"><el-icon><Refresh /></el-icon></button>
    </template>
  </div>
</template>

<style scoped>
.topbar-inner { height: var(--h-topbar); padding: 0 var(--s-4); display: flex; align-items: center; gap: var(--s-3); }
.page-status { flex: 1; min-width: 0; color: var(--c-text-secondary); font-size: var(--t-xs); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.topbar-inner .el-button + .el-button { margin-left: 0; }
.nav-btn { display: grid; place-items: center; width: 36px; height: 36px; border: 0; border-radius: var(--r-full); background: transparent; color: var(--c-text-secondary); font-size: 15px; line-height: 1; cursor: pointer; transition: background .15s, color .15s; }
.nav-btn:hover:not(:disabled) { background: var(--c-bg-inset); color: var(--c-text-primary); }
.nav-btn:disabled { opacity: .3; cursor: default; }
</style>
