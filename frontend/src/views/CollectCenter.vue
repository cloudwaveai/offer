<script setup>
// 采集中心:把两条采集线合并到一个页面,内部用 tab 分开,底层逻辑各自独立。
//   候选人采集(search)= CollectConsole,手动下发,无定时。
//   企业自动采集(company)= CompanySchedule,带定时调度 + 变动播报。
// 用 v-if 按激活 tab 挂载:同一时刻只有一个子页在跑轮询,避免两个定时器同时打同一接口。
import { computed, defineAsyncComponent } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Back } from '@element-plus/icons-vue'
import { returnToCollection } from '../desktop'
import PlatformLogo from '../components/PlatformLogo.vue'
const CollectConsole = defineAsyncComponent(() => import('./CollectConsole.vue'))
const CompanySchedule = defineAsyncComponent(() => import('./CompanySchedule.vue'))
const CollectionOverview = defineAsyncComponent(() => import('../components/CollectionOverview.vue'))
import CollectTaskQueue from '../components/CollectTaskQueue.vue'

// 默认落在候选人采集;切到企业 tab 才挂载 CompanySchedule(它自带定时配置/播报)
const route = useRoute()
const router = useRouter()
const desktop = window.__offerDesktop === true
const active = computed({
  get: () => ['company', 'search'].includes(route.query.tab) ? route.query.tab : desktop ? 'overview' : 'search',
  set: tab => router.replace({ query: { ...route.query, tab } }),
})
</script>

<template>
  <div class="content-inner">
    <div v-if="desktop && active !== 'overview'" class="collection-back"><el-button text :icon="Back" @click="returnToCollection(router)">返回采集</el-button><PlatformLogo platform="boss" /></div>
    <!-- 统一任务队列:放 tab 外,两条采集线的任务合在一张表,自带轮询 -->
    <CollectTaskQueue v-if="active !== 'overview'" />

    <el-tabs v-model="active" class="collect-tabs">
      <el-tab-pane v-if="desktop" label="采集概况" name="overview"><CollectionOverview v-if="active === 'overview'" /></el-tab-pane>
      <el-tab-pane label="候选人采集" name="search">
        <!-- v-if 而非 v-show:切走就卸载,停掉该子页的轮询定时器 -->
        <CollectConsole v-if="active === 'search'" />
      </el-tab-pane>
      <el-tab-pane label="企业自动采集" name="company">
        <CompanySchedule v-if="active === 'company'" />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<style scoped>
/* tab 头与下方内容留点呼吸空间;内容区沿用各子页自身样式 */
.collect-tabs :deep(.el-tabs__header) { margin-bottom: 16px; }
.collection-back { display: flex; align-items: center; gap: var(--s-3); margin-bottom: var(--s-4); }
</style>
