<script setup>
// 自动采集仪表盘 · 概况数字卡。父组件传 overview 对象,这里只负责展示。
import { computed } from 'vue'
const isDesktop = window.__offerDesktop === true

const props = defineProps({
  overview: { type: Object, default: () => ({}) },
})

// 数字卡定义:key 对应 overview 字段,label 中文,accent 决定强调色(有值/告警变色)
const cards = computed(() => {
  const o = props.overview || {}
  return [
    {
      key: 'nodes', label: '在线采集节点',
      value: o.online_company_nodes ?? 0,
      // 没有在线节点是危险状态(采不了),标红
      accent: (o.online_company_nodes ?? 0) > 0 ? 'ok' : 'danger',
    },
    { key: 'brands', label: '监控企业', value: o.watch_brands ?? 0, accent: '' },
    { key: 'tracks', label: '分类轨道', value: o.watch_tracks ?? 0, accent: '' },
    {
      key: 'queue', label: '排队/执行中',
      value: `${o.pending_tasks ?? 0}/${o.running_tasks ?? 0}`,
      // 排队积压多(>20)提醒关注
      accent: (o.pending_tasks ?? 0) > 20 ? 'warn' : '',
    },
    { key: 'today', label: '今日采集任务', value: o.today_tasks ?? 0, accent: '' },
    { key: 'casts', label: '今日播报', value: o.today_broadcasts ?? 0, accent: '' },
  ].filter(card => !isDesktop || card.key !== 'nodes')
})

// 状态行:是否已启用 + 下次运行时间
const statusText = computed(() => {
  const o = props.overview || {}
  if (!o.enabled) return '自动采集未启用'
  return o.next_run_at ? `下次运行 ${o.next_run_at}` : '已启用'
})
// 变动文档已独立成「变动文档」页(列所有历史周),这里不再展示文档横幅。
</script>

<template>
  <div class="ov-wrap">
    <div class="ov-cards">
      <div v-for="c in cards" :key="c.key" class="ov-card" :class="c.accent">
        <div class="ov-value">{{ c.value }}</div>
        <div class="ov-label">{{ c.label }}</div>
      </div>
    </div>
    <div class="ov-status" :class="{ off: !(overview && overview.enabled) }">
      <span class="ov-dot"></span>{{ statusText }}
    </div>
  </div>
</template>

<style scoped>
.ov-wrap { display: flex; flex-direction: column; gap: 10px; }
.ov-cards {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(120px, 1fr)); gap: 12px;
}
.ov-card {
  background: #fff; border: 1px solid #ebeef5; border-radius: 8px;
  padding: 16px 14px; text-align: center;
}
.ov-card.ok { border-color: #b7eb8f; background: #f6ffed; }
.ov-card.warn { border-color: #ffe58f; background: #fffbe6; }
.ov-card.danger { border-color: #ffccc7; background: #fff2f0; }
.ov-value { font-size: 24px; font-weight: 600; color: #303133; line-height: 1.2; }
.ov-card.ok .ov-value { color: #16a34a; }
.ov-card.warn .ov-value { color: #d97706; }
.ov-card.danger .ov-value { color: #dc2626; }
.ov-label { margin-top: 6px; font-size: 12px; color: #909399; }
.ov-status {
  display: flex; align-items: center; gap: 6px;
  font-size: 13px; color: #16a34a;
}
.ov-status.off { color: #909399; }
.ov-dot {
  width: 8px; height: 8px; border-radius: 50%; background: currentColor;
}
/* 窄屏:6 列挤不下时降到 3 列 */
@media (max-width: 900px) {
  .ov-cards { grid-template-columns: repeat(3, 1fr); }
}
</style>
