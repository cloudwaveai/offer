<script setup>
// 岗位变动表格:把新增/下架/薪资JD改动三类合成一张表,带类型列(色标)。
// 数据来自 /company/{id}/changes(或变动历史里的一条 h)。
import { computed, ref, watch } from 'vue'

const props = defineProps({
  changes: { type: Object, required: true },
})

// 三类变动摊平成表格行,带 kind 标记类型。改动行额外带 before/after 供"变化"列展示。
const rows = computed(() => {
  const c = props.changes || {}
  const out = []
  for (const j of (c.added || [])) {
    out.push({ kind: 'added', job_id: j.job_id, job_name: j.job_name,
      salary_desc: j.salary_desc, city_name: j.city_name })
  }
  for (const j of (c.removed || [])) {
    out.push({ kind: 'removed', job_id: j.job_id, job_name: j.job_name,
      salary_desc: j.salary_desc, city_name: j.city_name })
  }
  for (const j of (c.changed || [])) {
    out.push({ kind: 'changed', job_id: j.job_id, job_name: j.job_name,
      before: j.before, after: j.after })
  }
  return out
})

// 分页(抽屉窄,默认每页10条,变动多时不一次全渲染)。当前页对全量行切片。
const page = ref(1)
const pageSize = ref(10)
const pagedRows = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return rows.value.slice(start, start + pageSize.value)
})
// 数据变了(切换历史条目)回到第1页,免得停在越界空页
watch(() => rows.value.length, () => { page.value = 1 })

// 类型列展示:文案 + el-tag 色(新增绿/下架红/改动橙)
const KIND = {
  added: { label: '新增', type: 'success' },
  removed: { label: '下架', type: 'danger' },
  changed: { label: '改动', type: 'warning' },
}
function kindLabel(k) { return (KIND[k] || {}).label || k }
function kindType(k) { return (KIND[k] || {}).type || 'info' }

// 把一条改动的薪资/经验/学历拼成一行文本(用于 before→after 对比)
function diffText(o) {
  if (!o) return ''
  return [o.salary_desc, o.experience, o.degree].filter(Boolean).join(' / ')
}
</script>

<template>
  <div class="changes-box">
    <div class="chg-summary">
      相对上次采集({{ (changes.prev_time || changes.prev_batch) }})的变动
    </div>
    <el-table :data="pagedRows" size="small" style="width: 100%" row-key="job_id">
      <el-table-column label="类型" width="66">
        <template #default="{ row }">
          <el-tag :type="kindType(row.kind)" size="small" effect="plain">
            {{ kindLabel(row.kind) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="岗位" min-width="130">
        <template #default="{ row }">
          <span class="job-name">{{ row.job_name }}</span>
        </template>
      </el-table-column>
      <el-table-column label="薪资 · 城市 / 变化" min-width="200">
        <template #default="{ row }">
          <!-- 改动类型:before → after 对比;新增/下架:薪资·城市 -->
          <div v-if="row.kind === 'changed'" class="diff-row">
            <span class="diff-before">{{ diffText(row.before) }}</span>
            <span class="diff-arrow">→</span>
            <span class="diff-after">{{ diffText(row.after) }}</span>
          </div>
          <span v-else class="job-meta">
            {{ [row.salary_desc, row.city_name].filter(Boolean).join(' · ') || '—' }}
          </span>
        </template>
      </el-table-column>
      <template #empty>
        <div class="chg-none">本次相对上次无变动</div>
      </template>
    </el-table>
    <!-- 分页:总数按全量行算,超过一页才显示;抽屉窄用精简布局 -->
    <div class="chg-pager" v-if="rows.length > pageSize">
      <el-pagination
        small
        background
        layout="prev, pager, next, total"
        v-model:current-page="page"
        :page-size="pageSize"
        :total="rows.length" />
    </div>
  </div>
</template>

<style scoped>
.chg-summary { font-size: 12px; color: #909399; margin-bottom: 10px; }
.chg-none { font-size: 13px; color: #c0c4cc; padding: 8px 0; }
.job-name { font-size: 13px; color: #303133; font-weight: 500; }
.job-meta { font-size: 12px; color: #909399; }
.diff-row {
  font-size: 12px; display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
}
.diff-before { color: #909399; text-decoration: line-through; }
.diff-arrow { color: #d97706; }
.diff-after { color: #16a34a; font-weight: 500; }
.chg-pager { display: flex; justify-content: flex-end; margin-top: 10px; }
</style>
