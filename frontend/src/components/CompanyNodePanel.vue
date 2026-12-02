<script setup>
// 自动采集仪表盘 · 节点状态区。展示有 company 能力的采集节点在线/离线。
// nodes 由父组件传入(全部节点),这里过滤出企业监控能力的。
import { computed } from 'vue'
const isDesktop = window.__offerDesktop === true

const props = defineProps({
  nodes: { type: Array, default: () => [] },
})

// 只看有 company 能力的节点(自动采集靠这类节点执行)
const companyNodes = computed(() =>
  (props.nodes || []).filter((n) => (n.caps || '').includes('company')))

const onlineCount = computed(() =>
  companyNodes.value.filter((n) => n.online).length)

function fmtTime(t) {
  if (!t) return '从未'
  return String(t).replace('T', ' ').slice(0, 16)
}

// 能力标签中文化
const CAP_LABEL = { recruit: '招聘', company: '企业', ocr: 'OCR' }
function caps(n) {
  return (n.caps || '').split(',').map((c) => c.trim()).filter(Boolean)
    .map((c) => CAP_LABEL[c] || c)
}
</script>

<template>
  <div class="card table-card">
    <div class="card-head">
      <span class="card-title">采集节点</span>
      <span class="count-badge" :class="onlineCount ? 'ok' : 'danger'">
        {{ onlineCount }}/{{ companyNodes.length }} 在线
      </span>
    </div>

    <el-table :data="companyNodes" style="width: 100%">
      <el-table-column label="节点" min-width="160">
        <template #default="{ row }">
          <div class="node-cell">
            <span class="node-dot" :class="row.online ? 'on' : 'off'"></span>
            <span class="node-name">{{ row.hostname || row.node_id }}</span>
          </div>
        </template>
      </el-table-column>
      <el-table-column label="能力" width="160">
        <template #default="{ row }">
          <el-tag v-for="c in caps(row)" :key="c" size="small" effect="plain"
            class="cap-tag">{{ c }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="90">
        <template #default="{ row }">
          <span :class="row.online ? 'on-text' : 'off-text'">
            {{ row.online ? '在线' : '离线' }}
          </span>
        </template>
      </el-table-column>
      <el-table-column label="最后心跳" width="150">
        <template #default="{ row }">
          <span class="muted-text">{{ fmtTime(row.last_seen) }}</span>
        </template>
      </el-table-column>
      <template #empty>
        <div class="empty">{{ isDesktop ? '采集服务正在启动' : '没有企业监控能力的节点。请在采集节点菜单勾选「企业监控」并运行守护。' }}</div>
      </template>
    </el-table>

    <div v-if="companyNodes.length && !onlineCount" class="tip warn-tip">
      {{ isDesktop ? '采集服务未连接，请重新启动软件。' : '当前没有在线的企业监控节点,自动采集到点会跳过并告警。请确认节点已运行。' }}
    </div>
  </div>
</template>

<style src="../views/page.css"></style>
<style scoped>
.node-cell { display: flex; align-items: center; gap: 8px; }
.node-dot { width: 8px; height: 8px; border-radius: 50%; }
.node-dot.on { background: #16a34a; }
.node-dot.off { background: #c0c4cc; }
.node-name { font-size: 13px; color: #303133; }
.cap-tag { margin-right: 4px; }
.on-text { font-size: 12px; color: #16a34a; }
.off-text { font-size: 12px; color: #909399; }
.muted-text { font-size: 12px; color: #909399; }
.count-badge {
  font-size: 12px; border-radius: 8px; padding: 2px 10px; font-weight: 600;
}
.count-badge.ok { color: #16a34a; background: #f0fdf4; }
.count-badge.danger { color: #dc2626; background: #fef2f2; }
.warn-tip {
  margin-top: 10px; padding: 8px 12px; background: #fffbe6;
  border-radius: 6px; font-size: 12px; color: #d97706;
}
</style>
