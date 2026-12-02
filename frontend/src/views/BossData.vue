<script setup>
// BOSS直聘 - 数据页:候选人库筛选、表格、分页
import { ref, computed, onMounted, h } from 'vue'
import { useLatestRequest } from '../composables/useLatestRequest'
import { useRoute, useRouter } from 'vue-router'
import { ElButton, ElTag, ElMessage, ElMessageBox } from 'element-plus'
import { View, Clock, Search, Connection, WarningFilled } from '@element-plus/icons-vue'
import { getCandidates, getCandidateHistory, deleteCandidatesWithoutDetail } from '../api'
import MatchDialog from '../components/MatchDialog.vue'

const route = useRoute()
const router = useRouter()

const requestLatest = useLatestRequest()
const list = ref([])
const total = ref(0)
const loading = ref(false)
// detail: '' 全部 / 'yes' 仅有抓取详情 / 'no' 仅无详情
const filter = ref({ q: '', keyword: '', linked: '', detail: '' })

// —— 候选人详情对话框 ——
const detailVisible = ref(false)
const detailRow = ref(null)

function openDetail(row) {
  detailRow.value = row
  detailVisible.value = true
}

// —— 找简历库关联对话框 ——
const matchDialog = ref(false)
const matchCand = ref({ geek_id: '', name: '' })
function openMatch(row) {
  matchCand.value = { geek_id: row.geek_id, name: row.name || '' }
  matchDialog.value = true
}
// 查看关联的简历库人员完整信息:跳到人员页并按 person_id 定位
function handleViewPerson({ person_id }) {
  matchDialog.value = false
  router.push({ name: 'people', query: { person_id } })
}

// —— 变更历史对话框(独立弹窗)——
const historyVisible = ref(false)
const historyRow = ref(null)       // 当前查看历史的候选人
const history = ref([])            // 变更历史列表
const historyLoading = ref(false)

async function openHistory(row) {
  historyRow.value = row
  historyVisible.value = true
  history.value = []
  historyLoading.value = true
  try {
    const data = await getCandidateHistory(row.geek_id)
    history.value = data.items || []
  } catch (e) {
    // 拦截器已提示
  } finally {
    historyLoading.value = false
  }
}

// 关键字段名 -> 中文,变更历史展示用
const FIELD_LABELS = {
  active_desc: '活跃度', job_seek_status: '求职状态',
  expect_position: '期望职位', expect_salary: '期望薪资',
  company: '当前公司·职位', work_years: '工作年限', city: '城市',
}
function fieldLabel(f) {
  return FIELD_LABELS[f] || f
}

// 黑名单/重点标记功能已移除。脏数据在采集入库时丢弃,库里都是净数据。

// 详情里按顺序展示的字段(含表格里没放的年龄、个人优势)
const detailFields = [
  { key: 'name', label: '姓名' },
  { key: 'gender', label: '性别' },
  { key: 'age', label: '年龄' },
  { key: 'work_years', label: '工作年限' },
  { key: 'degree', label: '学历' },
  { key: 'school', label: '学校' },
  { key: 'major', label: '专业' },
  { key: 'expect_position', label: '期望职位' },
  { key: 'expect_salary', label: '期望薪资' },
  { key: 'city', label: '城市' },
  { key: 'company', label: '当前公司·职位' },
  { key: 'job_seek_status', label: '求职状态' },
  { key: 'active_desc', label: '活跃度' },
  { key: 'match_tags', label: '匹配标签' },
  { key: 'keyword', label: '来源关键词' },
  { key: 'seen_count', label: '被采次数' },
]
// 取值展示:空值统一显示占位横杠
function detailVal(key) {
  const v = detailRow.value?.[key]
  return v === null || v === undefined || v === '' ? '-' : v
}

// 分页,默认每页 10
const page = ref(1)
const size = ref(10)

// 表格行高与表头高度(px),用于按实际行数精确计算表格高度
const ROW_H = 44
const HEADER_H = 44

// 表格高度 = 表头 + 实际行数×行高。数据有多少表格就多高,下方不留白;
// 空数据时给一个最小高度用于显示空态提示。
const tableHeight = computed(() => {
  if (!list.value.length) return HEADER_H + 112
  return HEADER_H + list.value.length * ROW_H
})

// 行底色:斑马纹(脏数据已丢弃不入库,不再有脏数据红底标注)
function rowClass({ rowData, rowIndex }) {
  return rowIndex % 2 === 1 ? 'row-odd' : ''
}

// 性别单元格:自定义圆点 pill,男蓝女粉,比默认标签清爽
function genderCell(props) {
  const text = props.cellData
  if (text !== '男' && text !== '女') return h('span', { class: 'muted' }, '-')
  const cls = text === '男' ? 'gender-pill male' : 'gender-pill female'
  return h('span', { class: cls }, [
    h('span', { class: 'dot' }),
    text,
  ])
}

// 活跃度按新鲜度分级:越近越"暖/亮",越久越"淡"
// lv1 最活跃(刚刚/今日) lv2 较活跃(3日内/本周) lv3 一般(2周/本月) lv4 久(更早)
function activeLevel(v) {
  if (!v) return 0
  if (v.includes('刚刚') || v.includes('今日') || v.includes('在线')) return 1
  if (v.includes('3日') || v.includes('本周') || v.includes('3天')) return 2
  if (v.includes('2周') || v.includes('本月')) return 3
  return 4
}
function activeCell(props) {
  const v = props.cellData
  if (!v) return h('span', { class: 'muted' }, '-')
  return h('span', { class: `active-pill lv${activeLevel(v)}` }, v)
}

const columns = [
  { key: 'name', dataKey: 'name', title: '姓名', width: 90 },
  { key: 'gender', dataKey: 'gender', title: '性别', width: 70, align: 'center', cellRenderer: genderCell },
  { key: 'work_years', dataKey: 'work_years', title: '工作年限', width: 90 },
  { key: 'degree', dataKey: 'degree', title: '学历', width: 70 },
  { key: 'school', dataKey: 'school', title: '学校', width: 150 },
  { key: 'major', dataKey: 'major', title: '专业', width: 120 },
  { key: 'expect_position', dataKey: 'expect_position', title: '期望职位', width: 130 },
  { key: 'expect_salary', dataKey: 'expect_salary', title: '期望薪资', width: 100 },
  { key: 'city', dataKey: 'city', title: '城市', width: 80 },
  { key: 'company', dataKey: 'company', title: '当前公司·职位', width: 190 },
  { key: 'job_seek_status', dataKey: 'job_seek_status', title: '求职状态', width: 130, align: 'center' },
  { key: 'active_desc', dataKey: 'active_desc', title: '活跃度', width: 100, align: 'center', cellRenderer: activeCell },
  { key: 'match_tags', dataKey: 'match_tags', title: '匹配标签', width: 180 },
  { key: 'keyword', dataKey: 'keyword', title: '来源关键词', width: 100 },
  {
    key: 'op', title: '操作', width: 140, align: 'center', fixed: 'right',
    cellRenderer: (props) => {
      const row = props.rowData
      return h('div', { class: 'op-icons' }, [
        // 查看详情
        h(ElButton, {
          size: 'small', circle: true, icon: View, title: '查看详情',
          onClick: () => openDetail(row),
        }),
        // 找简历库关联:看这个采集到的人是不是简历库里已有的人
        h(ElButton, {
          size: 'small', circle: true, icon: Connection, title: '找简历库关联',
          onClick: () => openMatch(row),
        }),
        // 变更历史
        h(ElButton, {
          size: 'small', circle: true, icon: Clock, title: '变更历史',
          onClick: () => openHistory(row),
        }),
      ])
    },
  },
]

async function loadList() {
  loading.value = true
  try {
    const { linked, detail, ...rest } = filter.value
    const params = { ...rest, page: page.value, size: size.value }
    // 已绑定简历库筛选:已绑传 true,未绑传 false,全部不传
    if (linked === 'yes') params.linked = true
    else if (linked === 'no') params.linked = false
    // 抓取详情筛选:仅有详情传 true,仅无详情传 false,全部不传
    if (detail === 'yes') params.has_detail = true
    else if (detail === 'no') params.has_detail = false
    await requestLatest(options => getCandidates(params, options), data => {
      list.value = data.items
      total.value = data.total
    }, () => { loading.value = false })
  } catch (e) {
    // 拦截器已提示
  }
}

function doFilter() {
  page.value = 1
  loadList()
}
function resetFilter() {
  filter.value = { q: '', keyword: '', linked: '', detail: '' }
  page.value = 1
  loadList()
}
// 删除所有无抓取详情的候选人:二次确认(不可逆,连带清关联),完成后刷新
const deleting = ref(false)
async function delNoDetail() {
  try {
    await ElMessageBox.confirm(
      '将删除所有【没有抓取详情】的候选人(只有列表摘要、无工作/项目/教育经历),' +
      '并清掉它们的变更历史、任务留痕、简历库关联。此操作不可撤销,确定继续?',
      '删除无详情候选人',
      { type: 'warning', confirmButtonText: '确定删除', cancelButtonText: '取消' })
  } catch (e) {
    return  // 用户取消
  }
  deleting.value = true
  try {
    const data = await deleteCandidatesWithoutDetail()
    ElMessage.success(data.message || `已删除 ${data.deleted} 条`)
    page.value = 1
    await loadList()
  } catch (e) {
    // 拦截器已提示
  } finally {
    deleting.value = false
  }
}

function onPageChange(p) {
  page.value = p
  loadList()
}
function onSizeChange(s) {
  size.value = s
  page.value = 1
  loadList()
}

// 从关联跳转来:带 geek_id 就直接拉那一条并打开详情弹窗
async function locateFromQuery() {
  const gid = route.query.geek_id
  if (!gid) return false
  loading.value = true
  try {
    const data = await getCandidates({ geek_id: gid, page: 1, size: 1 })
    list.value = data.items
    total.value = data.total
    if (data.items.length && route.query.detail) openDetail(data.items[0])
    else if (!data.items.length) ElMessage.warning('该采集记录已不在库中')
  } catch (e) {
    // 拦截器已提示
  } finally {
    loading.value = false
  }
  // 清掉 query,避免刷新/翻页反复触发定位
  router.replace({ query: {} })
  return true
}

onMounted(async () => {
  if (!(await locateFromQuery())) loadList()
})
</script>

<template>
  <div class="content-inner data-page">
    <div class="page-heading">
      <div class="page-heading-main">
        <h1 class="page-title">候选人库</h1>
        <span class="page-heading-count">{{ total }} 人</span>
      </div>
      <el-dropdown trigger="click" :disabled="deleting || !total" @command="delNoDetail">
        <el-button :loading="deleting" :disabled="!total">更多操作</el-button>
        <template #dropdown>
          <el-dropdown-menu><el-dropdown-item command="delete-without-detail"><el-text type="danger">删除无详情候选人</el-text></el-dropdown-item></el-dropdown-menu>
        </template>
      </el-dropdown>
    </div>
    <section class="card table-card">
      <!-- @submit.prevent:拦掉原生表单提交,回车只走 @keyup.enter 搜索,不刷新整页 -->
      <el-form :model="filter" label-position="top" class="candidate-filters" @submit.prevent="doFilter">
        <el-form-item label="搜索">
          <el-input v-model="filter.q" placeholder="姓名、职位、公司或学校" clearable />
        </el-form-item>
        <!-- 已绑定:是否已关联到简历库人员,选完即刷新 -->
        <el-form-item label="简历库">
          <el-select v-model="filter.linked" :empty-values="[null, undefined]" @change="doFilter">
            <el-option label="全部" value="" />
            <el-option label="已绑定" value="yes" />
            <el-option label="未绑定" value="no" />
          </el-select>
        </el-form-item>
        <!-- 抓取详情:是否有深度详情(工作/项目/教育经历),选完即刷新 -->
        <el-form-item label="抓取详情">
          <el-select v-model="filter.detail" :empty-values="[null, undefined]" @change="doFilter">
            <el-option label="全部" value="" />
            <el-option label="有详情" value="yes" />
            <el-option label="无详情" value="no" />
          </el-select>
        </el-form-item>
        <el-form-item class="filter-actions">
          <el-button type="primary" native-type="submit">搜索</el-button>
          <el-button @click="resetFilter">重置</el-button>
        </el-form-item>
      </el-form>

      <!-- 高度按实际行数计算,10 条正好占满、无空白;超出视口时容器自身滚动 -->
      <div class="table-wrap" v-loading="loading" :style="{ height: `${tableHeight}px` }">
        <el-auto-resizer>
          <template #default="{ width }">
            <el-table-v2
              :columns="columns"
              :data="list"
              :width="width"
              :height="tableHeight"
              :row-height="ROW_H"
              :header-height="HEADER_H"
              :row-class="rowClass"
              fixed
            >
              <template #empty>
                <div class="empty-state">{{ filter.q || filter.linked || filter.detail ? '暂无符合条件的候选人' : '暂无候选人' }}</div>
              </template>
            </el-table-v2>
          </template>
        </el-auto-resizer>
      </div>

      <div v-if="total > 0" class="pager">
        <el-pagination
          background
          layout="total, sizes, prev, pager, next, jumper"
          :total="total"
          :current-page="page"
          :page-size="size"
          :page-sizes="[10, 20, 50, 100]"
          @current-change="onPageChange"
          @size-change="onSizeChange"
        />
      </div>
    </section>

    <!-- 候选人详情:表格列太挤放不下的完整信息在这看,含年龄、个人优势 -->
    <el-dialog v-model="detailVisible" width="680px" top="6vh" destroy-on-close
      class="cand-detail-dialog"
      :title="`候选人详情 - ${detailRow?.name || ''}`">
      <!-- 内容区固定高度 + 内部滚动:内容再长也只在弹窗内滚,不会撑破盖住表格 -->
      <div v-if="detailRow" class="detail-scroll">
        <!-- 基础字段:两列网格,label/value 成对 -->
        <div class="detail-grid">
          <div v-for="f in detailFields" :key="f.key" class="detail-item">
            <div class="detail-label">{{ f.label }}</div>
            <div class="detail-value">{{ detailVal(f.key) }}</div>
          </div>
        </div>
        <!-- 个人优势通常较长,单独整行、可换行 -->
        <div class="detail-section">
          <div class="detail-sec-title">个人优势</div>
          <div class="detail-adv">{{ detailVal('advantage') }}</div>
        </div>

        <!-- 以下几块是"点开候选人才有"的深度内容,来自 detail_json(采集时抓)。
             没抓到详情则整块不显示。 -->
        <template v-if="detailRow.detail_json">
          <!-- 完整自我描述(比列表卡片的个人优势更全) -->
          <div v-if="detailRow.detail_json.self_desc" class="detail-section">
            <div class="detail-sec-title">完整自我描述</div>
            <div class="detail-adv">{{ detailRow.detail_json.self_desc }}</div>
          </div>

          <!-- 工作经历 -->
          <div v-if="detailRow.detail_json.work_exp?.length" class="detail-section">
            <div class="detail-sec-title">工作经历</div>
            <div v-for="(w, i) in detailRow.detail_json.work_exp" :key="i" class="exp-item">
              <div class="exp-head">
                <span class="exp-title">{{ w.company }}</span>
                <span class="exp-sub">{{ w.position }}</span>
                <span class="exp-date">{{ w.start }} ~ {{ w.end }}</span>
              </div>
              <div v-if="w.responsibility" class="exp-desc">{{ w.responsibility }}</div>
            </div>
          </div>

          <!-- 项目经历 -->
          <div v-if="detailRow.detail_json.proj_exp?.length" class="detail-section">
            <div class="detail-sec-title">项目经历</div>
            <div v-for="(p, i) in detailRow.detail_json.proj_exp" :key="i" class="exp-item">
              <div class="exp-head">
                <span class="exp-title">{{ p.name }}</span>
                <span class="exp-sub">{{ p.role }}</span>
                <span class="exp-date">{{ p.start }} ~ {{ p.end }}</span>
              </div>
              <div v-if="p.description" class="exp-desc">{{ p.description }}</div>
            </div>
          </div>

          <!-- 教育经历 -->
          <div v-if="detailRow.detail_json.edu_exp?.length" class="detail-section">
            <div class="detail-sec-title">教育经历</div>
            <div v-for="(e, i) in detailRow.detail_json.edu_exp" :key="i" class="exp-item">
              <div class="exp-head">
                <span class="exp-title">{{ e.school }}</span>
                <span class="exp-sub">{{ e.major }} · {{ e.degree }}</span>
                <span class="exp-date">{{ e.start }} ~ {{ e.end }}</span>
              </div>
              <div v-if="e.tags?.length" class="exp-tags">
                <span v-for="(t, ti) in e.tags" :key="ti" class="exp-tag">{{ t }}</span>
              </div>
            </div>
          </div>
        </template>
      </div>
      <template #footer>
        <!-- 找简历库关联:看这个采集到的人是不是简历库里已有的人 -->
        <el-button :icon="Search" @click="openMatch(detailRow)">找简历库关联</el-button>
      </template>
    </el-dialog>

    <!-- 变更历史:独立弹窗,采集更新时关键字段的变化时间线 -->
    <el-dialog v-model="historyVisible" width="560px" top="8vh" destroy-on-close
      :title="`变更历史 - ${historyRow?.name || ''}`">
      <div v-loading="historyLoading" class="history-body">
        <div v-if="!historyLoading && !history.length" class="muted history-empty">
          暂无变更记录
        </div>
        <div v-for="(h, i) in history" :key="i" class="history-item">
          <span class="history-field">{{ fieldLabel(h.field) }}</span>
          <span class="history-old">{{ h.old_value || '(空)' }}</span>
          <span class="history-arrow">→</span>
          <span class="history-new">{{ h.new_value || '(空)' }}</span>
          <span class="history-time">{{ (h.changed_at || '').replace('T', ' ').slice(0, 16) }}</span>
        </div>
      </div>
    </el-dialog>

    <!-- 找简历库关联:给当前采集候选人在简历库里找候选并确认绑定;查看则跳人员页定位 -->
    <MatchDialog v-model="matchDialog" mode="candidate"
      :geek-id="matchCand.geek_id" :cand-name="matchCand.name"
      @view="handleViewPerson" />
  </div>
</template>

<!-- 全局引入:表格内部类和 h() 生成的 pill 需要不受 scoped 限制才能命中 -->
<style src="./page.css"></style>
<style scoped>
.data-page { display: flex; flex-direction: column; }
.candidate-filters { display: grid; grid-template-columns: minmax(240px, 1fr) 160px 160px auto; gap: 16px; align-items: end; }
.candidate-filters .el-form-item { margin-bottom: 20px; min-width: 0; }
.filter-actions { align-self: end; }
@media (max-width: 1120px) {
  .candidate-filters { grid-template-columns: minmax(240px, 1fr) minmax(140px, 1fr); }
}
/* 表格高度随内容,不再 flex 撑满;超过视口时内部滚动 */
.data-page :deep(.table-wrap) {
  flex: none;
  min-height: 0;
  max-height: calc(100vh - 330px);
  overflow: auto;
}

/* 详情对话框:两列网格,label 灰、value 深;个人优势整行铺开 */
/* 内容区固定最大高度 + 内部滚动:内容再长也只在弹窗内滚,不撑破盖住表格 */
.detail-scroll {
  max-height: 72vh;
  overflow-y: auto;
  padding-right: 6px;   /* 给滚动条留位,避免压住文字 */
}
/* 基础字段:两列网格,每格 label+value 一行 */
.detail-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 2px 24px;
}
.detail-item {
  display: flex;
  gap: 10px;
  padding: 8px 0;
  border-bottom: 1px dashed var(--line);
  font-size: 13px;
}
.detail-label {
  flex: none;
  width: 76px;
  color: var(--muted);
  text-align: right;
}
.detail-value {
  flex: 1;
  min-width: 0;
  color: var(--ink);
  word-break: break-all;
}
/* 分区块:个人优势/自我描述/工作·项目·教育经历,各带一个小标题,层次清晰 */
.detail-section {
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}
.detail-sec-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
  margin-bottom: 8px;
  padding-left: 8px;
  border-left: 3px solid var(--accent);
}
.detail-adv {
  white-space: pre-wrap;
  line-height: 1.75;
  font-size: 13px;
  color: var(--ink);
}

/* 工作/项目/教育经历:每条一个小块,标题行 + 描述 */
.exp-item {
  padding: 8px 0;
  border-bottom: 1px solid var(--line);
}
.exp-item:last-child { border-bottom: none; }
.exp-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 4px;
}
.exp-title { font-weight: 600; color: var(--ink); }
.exp-sub { color: var(--muted); font-size: 12px; }
.exp-date { margin-left: auto; color: var(--muted); font-size: 12px; }
.exp-desc {
  white-space: pre-wrap;
  line-height: 1.7;
  color: var(--ink);
  font-size: 12.5px;
}
.exp-tags { margin-top: 4px; }
.exp-tag {
  display: inline-block;
  padding: 1px 8px;
  margin-right: 6px;
  border-radius: 10px;
  background: var(--brand-soft, #eef6f2);
  color: var(--brand, #2b8a6f);
  font-size: 12px;
}

/* 变更历史弹窗内容区 */
.history-body { max-height: 60vh; min-height: 60px; overflow: auto; }
.history-empty { font-size: 13px; padding: 6px 0; }
.history-item {
  display: flex; align-items: center; gap: 8px;
  padding: 7px 0; font-size: 13px; border-bottom: 1px dashed var(--line);
}
.history-field {
  flex: none; width: 96px; color: var(--muted);
}
.history-old { color: #909399; text-decoration: line-through; }
.history-arrow { color: #c0c4cc; }
.history-new { color: var(--accent); font-weight: 500; }
.history-time { margin-left: auto; color: #c0c4cc; font-size: 12px; }
</style>
