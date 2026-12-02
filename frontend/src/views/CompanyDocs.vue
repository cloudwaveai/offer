<script setup>
// 变动文档:列出所有历史周的企业岗位变动飞书文档(按自然周,一周一份)。
// 文档由自动采集整轮汇总时追写生成,本页只读展示链接,绝不新建。
import { ref, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'
import { getWeekDocs } from '../api'

const docs = ref([])       // 历史周文档列表(最新周在前)
const loading = ref(false)

async function load() {
  loading.value = true
  try {
    const res = await getWeekDocs()
    docs.value = res.items || []
  } catch (e) {
    ElMessage.error('加载变动文档失败')
  } finally {
    loading.value = false
  }
}

// 本周判定:week_start(周一)是不是当前自然周的周一,给最新那份打"本周"标
function isThisWeek(weekStart) {
  const now = new Date()
  const day = (now.getDay() + 6) % 7          // 周一=0
  const monday = new Date(now)
  monday.setDate(now.getDate() - day)
  const y = monday.getFullYear()
  const m = String(monday.getMonth() + 1).padStart(2, '0')
  const d = String(monday.getDate()).padStart(2, '0')
  return weekStart === `${y}-${m}-${d}`
}

onMounted(load)
</script>

<template>
  <div class="page">
    <div class="page-title">变动文档</div>

    <div class="card">
      <div class="filter-bar">
        <span class="hint">
          企业岗位变动按自然周汇总成飞书文档(周一~周日一份),自动采集有变动时追写生成。
        </span>
        <el-button :icon="Refresh" @click="load" class="refresh-btn">刷新</el-button>
      </div>
    </div>

    <div class="card table-card">
      <el-table v-loading="loading" :data="docs" style="width: 100%">
        <el-table-column label="周期" min-width="220">
          <template #default="{ row }">
            <span class="week-range">{{ row.week_start }} ~ {{ row.week_end }}</span>
            <el-tag v-if="isThisWeek(row.week_start)" size="small" type="success"
              effect="plain" class="this-week">本周</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="建立时间" width="180">
          <template #default="{ row }">
            <span class="muted-text">
              {{ row.created_at ? row.created_at.replace('T', ' ').slice(0, 16) : '—' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="文档" min-width="160" align="right">
          <template #default="{ row }">
            <a :href="row.url" target="_blank" rel="noopener" class="doc-link">
              打开飞书文档
            </a>
          </template>
        </el-table-column>
        <template #empty>
          <div class="empty">
            还没有变动文档。自动采集开启并采到岗位变动后,会自动生成本周文档。
          </div>
        </template>
      </el-table>
    </div>
  </div>
</template>

<style src="./page.css"></style>
<style scoped>
.filter-bar { display: flex; align-items: center; gap: 12px; }
.hint { font-size: 13px; color: #909399; }
.refresh-btn { margin-left: auto; }
.week-range { font-size: 13px; color: #303133; font-weight: 500; }
.this-week { margin-left: 8px; }
.muted-text { font-size: 12px; color: #909399; }
.doc-link { color: #1d4ed8; font-weight: 600; text-decoration: none; }
.doc-link:hover { text-decoration: underline; }
</style>
