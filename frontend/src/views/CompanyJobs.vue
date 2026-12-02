<script setup>
// 企业岗位:看某关注企业实际在招岗位的完整信息(比"看变动"抽屉里的更全)。
// 数据来自 company_job_snapshot 表最近一批快照。一般从「关注企业」页点「看岗位」跳进来,
// 带 brand_id/brand_name/position_lv1(query);也可直接进本页,顶部选企业+轨道。
import { ref, onMounted, onBeforeUnmount, computed, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Refresh, Search, Loading } from '@element-plus/icons-vue'
import { getWatchBrands, getBrandPositions, getCompanyJobs, getCompanyJobJd, getExportTableUrl } from '../api'
import { useLatestRequest } from '../composables/useLatestRequest'
import { mapConcurrent } from '../api/parallel'

const route = useRoute()
const jobsRequest = useLatestRequest(), positionsRequest = useLatestRequest(), tableRequest = useLatestRequest()
let brandSequence = 0, disposed = false

// "全部"轨道的两种含义,别混:
//  ALL='__all__':前端伪 code,把该企业【各真实分类】的岗位聚合展示(有分类的公司)。
//  ALL_TRACK='__ALL__':后端真实哨兵轨道,无细分分类公司整体采存在这条轨道,直接查它。
const ALL = '__all__'
const ALL_TRACK = '__ALL__'

const brands = ref([])            // 关注的企业(下拉选)
const positions = ref([])         // 轨道下拉:头一项"全部"(聚合) + 各真实分类
const curBrandId = ref('')        // 当前选中企业 brand_id
const curPosition = ref(ALL)      // 当前轨道 code(ALL=全部聚合)
const selectedPosition = computed({
  get: () => positions.value.some(position => position.code === curPosition.value) ? curPosition.value : undefined,
  set: value => { curPosition.value = value },
})
const jobs = ref([])              // 目前在招岗位(最新批次;全部=各分类合并)
const expired = ref([])           // 已失效岗位(历史有、最新批次没了)
const viewMode = ref('active')    // 视图:active=目前在招 / expired=已失效
const batchInfo = ref({ batch_id: '', collected_at: '' })
const loading = ref(false)
const tableUrl = ref('')          // 当前企业已关联的多维表格链接(没导出过为空),常驻展示

// 只读取表格链接,不建表。没导出过就是空,正常,不当错误处理。
async function loadTableUrl(brandId) {
  tableUrl.value = ''
  if (!brandId) return
  try {
    await tableRequest(options => getExportTableUrl(brandId, options), res => { tableUrl.value = res.url || '' })
  } catch (e) {
    if (brandId === curBrandId.value) tableUrl.value = ''
  }
}
const keyword = ref('')           // 岗位名/城市模糊过滤(纯前端)
const page = ref(1)               // 当前页(分页)
const pageSize = ref(10)          // 每页条数(与人员库一致:默认10,梯度[10,20,50,100])
// JD 正文按需加载:列表只带 has_jd 标记,展开某行才发请求取正文。
// jdCache[job_id] = 正文字符串(已取到的才有键)。jdLoading 是正在请求中的 id 集合。
const jdCache = ref({})
const jdLoading = ref(new Set())
const jdRequests = new Map()
let jdGeneration = 0
function clearJdCache() {
  jdGeneration++
  for (const controller of jdRequests.values()) controller.abort()
  jdRequests.clear(); jdCache.value = {}; jdLoading.value = new Set()
}
onBeforeUnmount(() => { disposed = true; brandSequence++; clearJdCache() })

// 展开某行:有 JD 且没缓存就发请求,加载中显示转圈、拿到了直接渲染正文。
// el-table 原生展开行为,不拦截——JD 区用 loading 占位不会跳变。
async function onExpand(row, expandedRows) {
  const opened = Array.isArray(expandedRows)
    ? expandedRows.some((r) => r.job_id === row.job_id)
    : !!expandedRows
  if (!opened || !row.has_jd) return
  const id = row.job_id
  if (jdCache.value[id] !== undefined || jdLoading.value.has(id)) return
  jdLoading.value = new Set([...jdLoading.value, id])
  const generation = jdGeneration
  const controller = new AbortController()
  jdRequests.set(id, controller)
  try {
    const res = await getCompanyJobJd(curBrandId.value, id, { signal: controller.signal })
    if (generation !== jdGeneration) return
    jdCache.value[id] = res.post_description || ''
    const keys = Object.keys(jdCache.value)
    if (keys.length > 100) delete jdCache.value[keys[0]]
  } catch (e) {
    // Failed reads stay retryable; switched companies must not receive old JD content.
  } finally {
    if (generation === jdGeneration) {
      jdRequests.delete(id)
      const next = new Set(jdLoading.value)
      next.delete(id); jdLoading.value = next
    }
  }
}

// 当前企业名(下拉展示 + 标题用)
const curBrandName = computed(() => {
  const b = brands.value.find((x) => x.brand_id === curBrandId.value)
  return b ? (b.brand_name || b.brand_id) : ''
})

// 当前视图对应的岗位源(在招 or 已失效)
const curList = computed(() =>
  viewMode.value === 'expired' ? expired.value : jobs.value)

// 关键词过滤后的全量(岗位名/城市/HR名,大小写不敏感)——分页总数按它算
const filteredJobs = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return curList.value
  return curList.value.filter((j) =>
    (j.job_name || '').toLowerCase().includes(kw) ||
    (j.city_name || '').toLowerCase().includes(kw) ||
    (j.boss_name || '').toLowerCase().includes(kw))
})

// 当前页要展示的岗位(对过滤后的全量做分页切片)
const shownJobs = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return filteredJobs.value.slice(start, start + pageSize.value)
})

// 过滤词/视图/轨道变了,页码回到第1页,免得停在越界的空页
watch([keyword, viewMode, curPosition, curBrandId], () => { page.value = 1 })

// 分类下拉某项的展示文案:名字 + 当前视图对应的数字。
// 在招视图显示实际入库有效数(count),已失效视图显示已失效数(expired_count)。
// "全部"项(无 count 字段)只显名字不带数字。
function posLabel(p) {
  if (p.count === undefined && p.expired_count === undefined) return p.base
  const n = viewMode.value === 'expired' ? (p.expired_count || 0) : (p.count || 0)
  return `${p.base} (${n})`
}

// 拉关注企业列表(下拉用)
async function loadBrands() {
  const res = await getWatchBrands()
  brands.value = res.items || []
}

// 拉当前企业的轨道下拉。两类企业:
//  1. 有真实分类:头一项"全部"(前端聚合各分类) + 各真实分类。
//  2. 无细分分类:采集端用哨兵 __ALL__ 轨道整体采,数据存在 position_lv1='__ALL__'。
//     brand_position 表是空的,但 watch 表有 __ALL__ 轨道——从关注列表的
//     enabled_positions 认出它,给一个"全部"选项(直接查 __ALL__ 轨道,不聚合)。
async function loadPositions(brandId) {
  positions.value = []
  if (!brandId) return
  try {
    await positionsRequest(options => getBrandPositions(brandId, options), res => {
    const real = (res.items || [])
    if (real.length) {
      // 有真实分类:头一项"全部"(ALL=前端聚合各真实分类),其余是各分类。
      // count/expired_count 存原始值,下拉展示的数字由 posLabel 按当前视图动态拼
      // (在招显示实际入库数 count,已失效显示 expired_count),不在这里写死。
      positions.value.push({ code: ALL, base: '全部' })
      for (const p of real) {
        positions.value.push({
          code: p.code, base: p.name,
          count: p.count || 0, expired_count: p.expired_count || 0,
        })
      }
    } else if (hasAllTrack(brandId)) {
      // 无真实分类但开了 __ALL__ 轨道:给一个"全部"选项,直接查 __ALL__ 轨道
      positions.value.push({ code: ALL_TRACK, base: '全部' })
    }
    })
  } catch (e) {
    // 拉不到分类:轨道下拉为空,岗位区提示先探测分类
  }
}

// 该企业是否开了 __ALL__ 哨兵轨道(无细分分类公司的整体轨道)。
// 依据关注列表返回的 enabled_positions(watch 表里 position_lv1='__ALL__' 的轨道)。
function hasAllTrack(brandId) {
  const b = brands.value.find((x) => x.brand_id === brandId)
  return !!(b && (b.enabled_positions || []).some((p) => p.code === ALL_TRACK))
}

// 当前企业若没选中有效轨道,默认落到下拉第一项;带进来的分类若还在则保留。
// 第一项:有真实分类的公司=ALL(聚合);无分类公司=ALL_TRACK(__ALL__ 轨道)。
function pickDefaultPosition() {
  if (!positions.value.length) { curPosition.value = ''; return }
  const hit = positions.value.find((p) => p.code === curPosition.value)
  if (!hit) curPosition.value = positions.value[0].code   // 默认第一项
}

// "全部":遍历各真实分类分别拉岗位,合并去重(同 job_id 只留一条)。
// 已失效同理合并。批次时间取各分类里最新的一个。
async function loadAllJobs(brandId, requestOptions) {
  // 真实分类轨道(下拉里除"全部"外的项)
  const codes = positions.value.filter((p) => p.code !== ALL).map((p) => p.code)
  // 兼容"先无分类采过 __ALL__、后又探测出真实分类"的企业:__ALL__ 里的旧岗位不在
  // 真实分类轨道里,聚合时补查一次 __ALL__ 轨道,避免那批岗位成孤儿永不显示。
  if (hasAllTrack(brandId) && !codes.includes(ALL_TRACK)) {
    codes.push(ALL_TRACK)
  }
  const jobMap = new Map()
  const expMap = new Map()
  let latest = ''
  const results = await mapConcurrent(codes, 3, code => getCompanyJobs(brandId, code, requestOptions), requestOptions)
  for (const res of results) {
    for (const j of (res.jobs || [])) if (!jobMap.has(j.job_id)) jobMap.set(j.job_id, j)
    for (const e of (res.expired || [])) if (!expMap.has(e.job_id)) expMap.set(e.job_id, e)
    if (res.collected_at && res.collected_at > latest) latest = res.collected_at
  }
  return { jobs: [...jobMap.values()], expired: [...expMap.values()], batch_id: '', collected_at: latest }
}

// 加载当前企业+轨道的岗位:目前在招 + 已失效
async function loadJobs() {
  const brandId = curBrandId.value, position = curPosition.value
  clearJdCache()
  loading.value = true
  await jobsRequest(async options => {
    if (!brandId) return {}
    return position === ALL ? loadAllJobs(brandId, options) : getCompanyJobs(brandId, position, options)
  }, res => {
    jobs.value = res.jobs || []; expired.value = res.expired || []
    batchInfo.value = { batch_id: res.batch_id || '', collected_at: res.collected_at || '' }
  }, () => { loading.value = false })
}

// 切企业:重载该企业的轨道列表,默认落到"全部",再拉岗位
async function onBrandChange(brandId, position = ALL) {
  if (disposed) return
  const sequence = ++brandSequence
  clearJdCache()
  tableUrl.value = ''
  void tableRequest(async () => ({}), () => {})
  curPosition.value = position
  // Cancel jobs from the previous company while the new classifications are loading.
  await jobsRequest(async () => ({}), () => { jobs.value = []; expired.value = [] })
  if (sequence !== brandSequence) return
  await loadPositions(brandId)
  if (sequence !== brandSequence) return
  pickDefaultPosition()
  await loadJobs()
  if (sequence === brandSequence) loadTableUrl(brandId)
}

// 切轨道:重拉岗位
function onPositionChange() {
  loadJobs()
}

onMounted(async () => {
  await loadBrands()
  if (disposed) return
  // 从「关注企业」跳转带来的 query:定位到指定企业+轨道
  const qBrand = route.query.brand_id || ''
  const qPos = route.query.position_lv1 || ''
  if (qBrand) {
    curBrandId.value = qBrand
    await onBrandChange(qBrand, qPos || ALL)
  } else if (brands.value.length) {
    // 没带参数:默认选第一个企业
    curBrandId.value = brands.value[0].brand_id
    await onBrandChange(curBrandId.value)
  }
})
</script>

<template>
  <div class="content-inner company-jobs-page">
    <div class="page-heading">
      <h1 class="page-title">企业岗位</h1>
      <div v-if="tableUrl" class="page-heading-actions">
        <a :href="tableUrl" target="_blank" rel="noopener noreferrer" class="table-link">查看多维表格</a>
      </div>
    </div>

    <section class="card">
      <el-form label-position="top" class="filter-bar" @submit.prevent>
        <el-form-item label="企业">
        <el-select v-model="curBrandId" placeholder="选择企业" filterable
          class="brand-select" @change="onBrandChange">
          <el-option v-for="b in brands" :key="b.brand_id"
            :label="b.brand_name || b.brand_id" :value="b.brand_id" />
        </el-select>
        </el-form-item>
        <el-form-item label="岗位分类">
        <el-select v-model="selectedPosition" placeholder="全部分类" class="pos-select"
          :disabled="!positions.length" @change="onPositionChange">
          <el-option v-for="p in positions" :key="p.code"
            :label="posLabel(p)" :value="p.code" />
        </el-select>
        </el-form-item>
        <el-form-item label="搜索岗位">
        <el-input v-model="keyword" placeholder="岗位名称、城市或 HR"
          :prefix-icon="Search" clearable class="kw-input" />
        </el-form-item>
      </el-form>
    </section>

    <div class="card table-card">
      <div class="jobs-table-toolbar">
        <el-radio-group v-model="viewMode" class="view-switch">
          <el-radio-button value="active">目前在招 {{ jobs.length }}</el-radio-button>
          <el-radio-button value="expired">已失效 {{ expired.length }}</el-radio-button>
        </el-radio-group>
        <span class="batch-info" v-if="batchInfo.collected_at">最近采集 {{ batchInfo.collected_at }}</span>
        <el-button :icon="Refresh" :disabled="!curBrandId" @click="loadJobs">刷新</el-button>
      </div>
      <el-table v-loading="loading" :data="shownJobs" style="width: 100%"
        row-key="job_id" @expand-change="onExpand">
        <el-table-column type="expand">
          <template #default="{ row }">
            <div class="job-detail">
              <div class="detail-row" v-if="row.labels && row.labels.length">
                <span class="detail-label">标签</span>
                <el-tag v-for="t in row.labels" :key="t" size="small"
                  effect="plain" class="detail-tag">{{ t }}</el-tag>
              </div>
              <div class="detail-row" v-if="row.skills && row.skills.length">
                <span class="detail-label">技能</span>
                <el-tag v-for="t in row.skills" :key="t" size="small"
                  type="warning" effect="plain" class="detail-tag">{{ t }}</el-tag>
              </div>
              <div class="detail-row" v-if="row.welfare && row.welfare.length">
                <span class="detail-label">福利</span>
                <el-tag v-for="t in row.welfare" :key="t" size="small"
                  type="success" effect="plain" class="detail-tag">{{ t }}</el-tag>
              </div>
              <div class="detail-row">
                <span class="detail-label">地点</span>
                <span class="detail-val">
                  {{ [row.city_name, row.area_district, row.business_district]
                    .filter(Boolean).join(' · ') || '未知' }}
                </span>
              </div>
              <!-- JD 正文:展开时按需请求。加载中显示转圈占位(不先显示"暂无"再跳变),
                   拿到后渲染正文。无 JD 的岗位不显示。 -->
              <div class="detail-row" v-if="row.has_jd">
                <span class="detail-label">JD</span>
                <span v-if="jdLoading.has(row.job_id)" class="detail-val jd-loading">
                  <el-icon class="is-loading"><Loading /></el-icon>
                </span>
                <span v-else-if="jdCache[row.job_id]" class="detail-val jd-text">{{ jdCache[row.job_id] }}</span>
                <span v-else class="detail-val muted-text">暂无 JD 正文</span>
              </div>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="岗位" min-width="200">
          <template #default="{ row }">
            <span class="job-name">{{ row.job_name }}</span>
          </template>
        </el-table-column>
        <el-table-column label="薪资" width="150">
          <template #default="{ row }">
            <span class="salary">{{ row.salary_desc || '-' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="城市" width="100">
          <template #default="{ row }">{{ row.city_name || '-' }}</template>
        </el-table-column>
        <el-table-column label="经验" width="90">
          <template #default="{ row }">{{ row.experience || '-' }}</template>
        </el-table-column>
        <el-table-column label="学历" width="90">
          <template #default="{ row }">{{ row.degree || '-' }}</template>
        </el-table-column>
        <el-table-column label="HR" min-width="140">
          <template #default="{ row }">
            <span v-if="row.boss_name" class="hr-cell">
              {{ row.boss_name }}
              <span class="hr-title" v-if="row.boss_title">· {{ row.boss_title }}</span>
            </span>
            <span v-else class="muted-text">-</span>
          </template>
        </el-table-column>
        <!-- 已失效视图专属:该岗位最后一次被采到的时间(=下架前最后见到) -->
        <el-table-column v-if="viewMode === 'expired'" label="最后见到" width="160">
          <template #default="{ row }">
            <span class="muted-text">{{ row.collected_at || '-' }}</span>
          </template>
        </el-table-column>
        <template #empty>
          <div class="empty-state">
            <template v-if="!curBrandId">请选择企业</template>
            <template v-else-if="!positions.length">
              暂无已采集的岗位分类
            </template>
            <template v-else-if="viewMode === 'expired'">
              暂无已失效岗位
            </template>
            <template v-else-if="keyword && curList.length">暂无符合条件的岗位</template>
            <template v-else>暂无岗位数据</template>
          </div>
        </template>
      </el-table>

      <!-- 分页:总数按过滤后的全量算,切页/改每页大小只切前端已加载的数据 -->
      <div class="pager" v-if="filteredJobs.length">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :page-sizes="[10, 20, 50, 100]"
          :total="filteredJobs.length"
          layout="total, sizes, prev, pager, next, jumper"
          background />
      </div>
    </div>
  </div>
</template>

<style src="./page.css"></style>
<style scoped>
.filter-bar { display: grid; grid-template-columns: minmax(200px, 1fr) minmax(160px, .7fr) minmax(240px, 1.2fr); gap: 20px; }
.filter-bar .el-form-item { min-width: 0; margin-bottom: 0; }
.brand-select, .pos-select, .kw-input { width: 100%; }
.jobs-table-toolbar { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; margin-bottom: 16px; }
.view-switch { margin-right: auto; }
.batch-info { font-size: 12px; color: var(--c-text-secondary); }
.table-link { color: var(--c-accent); font-size: 13px; text-decoration: none; margin-right: 4px; }
.table-link:hover { text-decoration: underline; }
.job-name { font-size: 13px; color: #303133; font-weight: 500; }
.salary { color: var(--c-text-primary); font-weight: 600; font-size: 13px; }
.hr-cell { font-size: 13px; color: #303133; }
.hr-title { color: #909399; font-size: 12px; }
.muted-text { color: #909399; }
.job-detail { padding: 8px 40px; }
.detail-row { display: flex; align-items: flex-start; gap: 8px; margin-bottom: 8px; }
.detail-label {
  flex: 0 0 40px; font-size: 12px; color: #909399; padding-top: 3px;
}
.detail-tag { margin-right: 4px; margin-bottom: 4px; }
.detail-val { font-size: 13px; color: #606266; }
.jd-loading { color: #909399; }
/* JD 正文:保留原文换行,限宽便于阅读 */
.jd-text { white-space: pre-wrap; line-height: 1.6; max-width: 900px; }
.pager { display: flex; justify-content: flex-end; margin-top: 14px; }
@media (max-width: 1120px) { .filter-bar { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
</style>
