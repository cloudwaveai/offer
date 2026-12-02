<script setup>
// 采集中心 · 统一任务队列:候选人(search)+ 企业(company)+ OCR 任务合在一张表,
// 用「类型」列区分。轮询当前页,操作按 mode 分派(终止/取消/删除)。
// 候选人任务的入库数可点开看采到的人;企业任务展示"企业名·分类"。
import { ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useRouter } from 'vue-router'
import { usePolling } from '../composables/usePolling'
import { useLatestRequest } from '../composables/useLatestRequest'
import {
  getCollectTasks, deleteCollectTask, cancelCollectTask, getTaskCandidates,
} from '../api'

const router = useRouter()
const isDesktop = window.__offerDesktop === true
const tasks = ref([])
const total = ref(0)
const emptySummary = () => ({ pending: 0, running: 0, done: 0, failed: 0 })
const summary = ref(emptySummary())
const error = ref(''), loading = ref(false)

// 服务端分页，状态统计覆盖完整任务历史。
const page = ref(1)
const pageSize = ref(10)
const pagedTasks = tasks
// 页大小变化时回到第一页；删除后页码由服务端夹回合法范围。
watch([page, pageSize], ([current, size], [, previousSize]) => {
  if (size !== previousSize && current !== 1) { page.value = 1; return }
  void refresh({ cancel: true })
})

// 类型标签:mode → 中文 + 色
const MODE = {
  search: { label: '候选人', type: 'primary' },
  company: { label: '企业岗位', type: 'warning' },
  ocr: { label: '简历识别', type: 'info' },
}
function modeLabel(m) { return (MODE[m] || { label: m || 'search' }).label }
function modeType(m) { return (MODE[m] || { type: 'info' }).type }

// 状态 → 中文 + 色
const STATUS = {
  pending: { label: '待领取', type: 'info' },
  running: { label: '采集中', type: 'warning' },
  done: { label: '已完成', type: 'success' },
  failed: { label: '失败', type: 'danger' },
}
function stLabel(s) { return (STATUS[s] || { label: s }).label }
function stType(s) { return (STATUS[s] || { type: 'info' }).type }

// 队列各状态计数

// 目标展示:候选人任务显示关键词;企业任务显示"企业名·分类"(从 params 取)
function target(row) {
  const p = row.params || {}
  if (row.mode === 'company') {
    const name = p.brand_name || p.brand_id || '—'
    const tracks = p.tracks || []
    const posCnt = tracks.length
    return posCnt ? `${name}（${posCnt}个分类）` : name
  }
  return row.keyword || p.brand_name || p.brand_id || '—'
}

function fmtTime(t) {
  if (!t) return '—'
  return String(t).replace('T', ' ').slice(5, 16)
}

// 首次进入、手动刷新或任务操作后加载当前页。
async function loadTasks(options) {
  const requestedPage = page.value, requestedSize = pageSize.value
  const current = () => !options.signal.aborted && requestedPage === page.value && requestedSize === pageSize.value
  loading.value = true
  try {
    const t = await getCollectTasks({ page: requestedPage, size: requestedSize }, options)
    if (!current()) return
    tasks.value = t.items || []
    total.value = t.total || 0
    summary.value = t.summary
    error.value = ''
    if (t.page !== page.value) page.value = t.page
  } catch {
    if (current()) {
      tasks.value = []; total.value = 0; summary.value = emptySummary()
      error.value = '任务队列读取失败，请刷新重试'
    }
  } finally { if (!options.signal.aborted) loading.value = false }
}
const { refresh } = usePolling(loadTasks, 0)

// 删除/取消(pending 取消、done/failed 删除;running 后端会拒 409)
async function removeTask(row) {
  const tip = row.status === 'pending' ? '取消这条待领取的任务?' : '删除这条任务记录?'
  try {
    await ElMessageBox.confirm(tip, '确认', { type: 'warning' })
  } catch { return }
  try {
    await deleteCollectTask(row.id)
    ElMessage.success(row.status === 'pending' ? '已取消' : '已删除')
    await refresh()
  } catch (e) { /* 拦截器已提示(如 409) */ }
}

// 终止卡在采集中的死任务
async function terminateTask(row) {
  try {
    await ElMessageBox.confirm(
      '确认终止这条采集中的任务?若节点其实还在跑,终止后它的回报会被忽略、不再入库。',
      '终止采集', { type: 'warning' })
  } catch { return }
  try {
    await cancelCollectTask(row.id)
    ElMessage.success('已终止')
    await refresh()
  } catch (e) { /* 拦截器已提示 */ }
}

// —— 查看某条候选人任务采到的人(仅 search 任务有意义)——
const candDialog = ref(false)
const candLoading = ref(false)
const candList = ref([])
const candTask = ref(null)
const candidatesRequest = useLatestRequest()
async function viewCandidates(row) {
  candTask.value = row
  candDialog.value = true
  candLoading.value = true
  candList.value = []
  try {
    await candidatesRequest(options => getTaskCandidates(row.id, options), data => {
      candList.value = data.items || []
    }, () => { candLoading.value = false })
  } catch (e) { /* 拦截器已提示 */ }
}
function gotoCandidate(c) {
  if (!c.in_lib) return
  router.push({ name: 'data', query: { geek_id: c.geek_id } })
}

</script>

<template>
  <section class="card table-card">
    <div class="card-head">
      <span class="card-title">任务队列</span>
      <div class="head-actions">
        <span class="q-badges">
          <span class="qb info">待领取 {{ summary.pending }}</span>
          <span class="qb warn">采集中 {{ summary.running }}</span>
          <span class="qb ok">完成 {{ summary.done }}</span>
          <span class="qb danger">失败 {{ summary.failed }}</span>
        </span>
        <span class="count-badge">{{ total }} 条</span>
        <el-button size="small" @click="refresh">刷新</el-button>
      </div>
    </div>

    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <el-table :data="pagedTasks" v-loading="loading" class="el-table-v" style="width: 100%"
      empty-text="暂无任务。在下方「候选人采集」下发,或「企业自动采集」跑一轮。">
      <el-table-column prop="id" label="#" width="56" align="center" />
      <el-table-column label="类型" width="90">
        <template #default="{ row }">
          <el-tag :type="modeType(row.mode)" size="small" effect="plain">
            {{ modeLabel(row.mode) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="目标" min-width="180" show-overflow-tooltip>
        <template #default="{ row }">
          <span class="target-cell">{{ target(row) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="96">
        <template #default="{ row }">
          <el-tag :type="stType(row.status)" size="small" effect="plain">
            {{ stLabel(row.status) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="入库" width="72" align="center">
        <template #default="{ row }">
          <!-- 候选人任务:入库数可点开看采到的人;其它类型只显示数字 -->
          <span v-if="row.mode !== 'company' && row.mode !== 'ocr'"
            class="ingest-num" :class="{ zero: !row.ingested, clickable: row.ingested }"
            @click="row.ingested && viewCandidates(row)">{{ row.ingested || 0 }}</span>
          <span v-else class="ingest-num" :class="{ zero: !row.ingested }">{{ row.ingested || 0 }}</span>
        </template>
      </el-table-column>
      <el-table-column v-if="!isDesktop" label="节点" width="120">
        <template #default="{ row }">
          <span class="muted-cell">{{ row.node_id || '—' }}</span>
        </template>
      </el-table-column>
      <el-table-column label="结果" min-width="200" show-overflow-tooltip>
        <template #default="{ row }">
          <span class="muted-cell">{{ row.result_msg || '—' }}</span>
        </template>
      </el-table-column>
      <el-table-column label="下发时间" width="112" align="right">
        <template #default="{ row }">
          <span class="muted-cell">{{ fmtTime(row.created_at) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="76" align="center">
        <template #default="{ row }">
          <el-button v-if="row.status === 'running'" link type="warning" size="small"
            @click="terminateTask(row)">终止</el-button>
          <el-button v-else link type="danger" size="small"
            @click="removeTask(row)">
            {{ row.status === 'pending' ? '取消' : '删除' }}
          </el-button>
        </template>
      </el-table-column>
    </el-table>

    <div v-if="total" class="task-pager">
      <el-pagination
        v-model:current-page="page"
        v-model:page-size="pageSize"
        :page-sizes="[10, 20, 50, 100]"
        :total="total"
        layout="total, sizes, prev, pager, next"
        background small />
    </div>

    <!-- 候选人任务采到的人清单 -->
    <el-dialog v-model="candDialog" width="640px" destroy-on-close
      :title="candTask ? `任务 #${candTask.id} 采集的候选人(${candList.length} 人)` : '采集的候选人'">
      <el-table :data="candList" v-loading="candLoading" max-height="440"
        empty-text="这条任务没有采到候选人">
        <el-table-column type="index" label="#" width="50" align="center" />
        <el-table-column prop="name" label="姓名" width="110" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="cand-name" :class="{ linkable: row.in_lib }"
              @click="gotoCandidate(row)">{{ row.name || '(未知)' }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="expect_position" label="期望职位" min-width="150"
          show-overflow-tooltip />
        <el-table-column prop="city" label="城市" width="90" />
        <el-table-column prop="active_desc" label="活跃度" width="100" />
        <el-table-column label="状态" width="80" align="center">
          <template #default="{ row }">
            <span class="cand-lib" :class="{ gone: !row.in_lib }">
              {{ row.in_lib ? '在库' : '已删' }}</span>
          </template>
        </el-table-column>
      </el-table>
    </el-dialog>
  </section>
</template>

<style src="../views/page.css"></style>
<style scoped>
.head-actions { display: inline-flex; align-items: center; gap: 10px; margin-left: auto; }
.q-badges { display: inline-flex; gap: 6px; }
.qb { font-size: 11px; border-radius: 8px; padding: 1px 8px; font-weight: 600; }
.qb.info { color: #6b7280; background: #f3f4f6; }
.qb.warn { color: #d97706; background: #fffbeb; }
.qb.ok { color: #16a34a; background: #f0fdf4; }
.qb.danger { color: #dc2626; background: #fef2f2; }

.task-pager { display: flex; justify-content: flex-end; margin-top: 12px; }
.target-cell { font-weight: 500; color: #374151; }
.muted-cell { font-size: 12px; color: #909399; }
.ingest-num { font-weight: 600; color: var(--accent); font-variant-numeric: tabular-nums; }
.ingest-num.zero { color: #c0c4cc; font-weight: 400; }
.ingest-num.clickable { cursor: pointer; text-decoration: underline; text-underline-offset: 2px; }
.ingest-num.clickable:hover { filter: brightness(1.15); }
.cand-name.linkable { color: var(--accent); cursor: pointer; }
.cand-name.linkable:hover { text-decoration: underline; }
.cand-lib { font-size: 12px; color: #1f9254; }
.cand-lib.gone { color: #c0c4cc; }
</style>
