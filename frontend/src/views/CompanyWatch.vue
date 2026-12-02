<script setup>
// 企业监控:关注特定企业(可分职位类型)的在招岗位,看每次采集的变动。
// 数据由企业线采集节点按关注列表逐个拉取回传;本页只管关注列表 + 看变动。
import { ref, onMounted, computed } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
// 操作列图标:Search探测/Promotion立即采集(派单)/Briefcase看岗位(职位)/Tickets变动历史(记录列表)/Delete移除
import { Plus, Delete, Refresh, Search, Promotion, Briefcase, Tickets } from '@element-plus/icons-vue'
import {
  getWatchBrands, addCompanyWatch, deleteBrandWatch, getCompanyChangeHistory,
  getCollectNodes, createCollectTask, getBrandPositions, setBrandPositionsWatch,
} from '../api'
import CompanyChanges from './CompanyChanges.vue'

const router = useRouter()
const brands = ref([])           // 关注的企业列表(一企业一行)
const loading = ref(false)
const companyNodes = ref([])     // 有 company 能力的在线节点(立即采集派单用)

// 加关注对话框(只填企业,不选职类)
const dlgVisible = ref(false)
const adding = ref(false)
const form = ref({ brand_id: '', brand_name: '', note: '' })
// 实时预览:从当前输入里识别出的 brandId(整段粘贴时能立刻核对对不对)
const detectedBrandId = computed(() => extractBrandId(form.value.brand_id))

// 管理分类对话框
const posDlgVisible = ref(false)
const posSaving = ref(false)
const posLoading = ref(false)
const curBrand = ref(null)       // 当前管理分类的企业
const brandPositions = ref([])   // 该企业真实职类(带岗位数)
const pickedCodes = ref([])      // 勾选要监控的职类 code

// 变动详情抽屉
const drawerVisible = ref(false)
const history = ref([])          // 当前查看轨道的【完整变动历史】(每次采集相对上次,最新在前)
const changesLoading = ref(false)
const curWatch = ref(null)       // 当前查看的轨道(标题用)

// brandId 字符集:BOSS 的 encryptBrandId 是 字母/数字/~/-(结尾常带 ~~,不能丢)。
// 用它兜底校验,也用来从整段文本里"捞"出 id。
const BRAND_ID_CHARS = /^[A-Za-z0-9~_-]+$/

// 从用户粘贴的内容里抽 brandId。用户常整段复制,得宽容点,覆盖多种形式:
//   1) 标准链接 /gongsi/<id>.html?...      ← 最常见
//   2) 链接没有 .html(复制时被截断)
//   3) query 里带 company_name_<id>_custompage 这种
//   4) 直接粘纯 id(可能前后带空格/文字)
// 抽不到返回空串,submitAdd 会提示。绝不把含 / ? 的脏串当 id 存
//(brand_id 会当 URL 路径段用,含特殊字符会导致后续接口全 404 且删不掉)。
function extractBrandId(input) {
  const s = (input || '').trim()
  if (!s) return ''
  // 1) 标准 /gongsi/<id>.html —— id 里允许 ~ - _,别用 . ? / 空格作边界
  let m = s.match(/\/gongsi\/([A-Za-z0-9~_-]+)\.html/)
  if (m) return m[1]
  // 2) /gongsi/<id> 后面没有 .html(被截断了),取到遇 ? / 空格为止
  m = s.match(/\/gongsi\/([A-Za-z0-9~_-]+)/)
  if (m) return m[1]
  // 3) query 里的 company_name_<id>_custompage 形式
  m = s.match(/company_name_([A-Za-z0-9~_-]+?)_custompage/)
  if (m) return m[1]
  // 4) 整串本身就是个合法 id(用户直接粘了 id)
  if (BRAND_ID_CHARS.test(s)) return s
  // 5) 兜底:从整段文本里捞最长的一段"像 id"的子串(长度>=12,含数字)。
  //    BOSS 的 brandId 是长串字母数字,普通单词命不中这个长度阈值。
  const cands = s.match(/[A-Za-z0-9~_-]{12,}/g) || []
  const hit = cands.filter((c) => /\d/.test(c))
    .sort((a, b) => b.length - a.length)[0]
  return hit || ''
}

// brandId 合法性:只允许字母/数字/~/-/_,不含 / ? # 空格等
function isValidBrandId(id) {
  return BRAND_ID_CHARS.test(id)
}

async function loadBrands() {
  loading.value = true
  try {
    // 拦截器已剥离一层,返回值直接是响应体 {items},不能再解构 .data
    const res = await getWatchBrands()
    brands.value = res.items || []
  } finally {
    loading.value = false
  }
}

// 拉有 company 能力的在线节点(立即采集要派给这类节点)
async function loadNodes() {
  try {
    const res = await getCollectNodes()
    companyNodes.value = (res.items || []).filter(
      (n) => n.online && (n.caps || '').includes('company'))
  } catch (e) {
    companyNodes.value = []
  }
}

// 派一条 company 采集任务。positionCodes 为分类 code 数组(多个也只建【一条】任务——
// 后端把它们打包进 params.tracks,节点侧内部循环逐分类采,不再是"一勾选N个分类=N条任务")。
// 传单个分类就传 [code];探测分类传空数组 + detectOnly=true。
// forceNode:指定节点则直接派,不再 loadNodes/弹框。
// 返回派出的节点 id;失败返回 false。
async function dispatchCompanyTask(brand, positionCodes = [], detectOnly = false, forceNode = '') {
  let targetNode = forceNode
  if (!targetNode) {
    await loadNodes()
    if (!companyNodes.value.length) {
      ElMessage.warning('没有在线的企业监控节点。请在采集节点菜单3勾选「企业监控」并运行守护采集(菜单4)。')
      return false
    }
    targetNode = companyNodes.value[0].node_id
    if (companyNodes.value.length > 1) {
      try {
        const { value } = await ElMessageBox.prompt(
          `派给哪个节点?可选:${companyNodes.value.map((n) => n.node_id).join(', ')}`,
          '选择采集节点', { inputValue: targetNode })
        targetNode = (value || '').trim() || targetNode
      } catch { return false }
    }
  }
  try {
    await createCollectTask({
      mode: 'company',
      brand_id: brand.brand_id,
      position_lv1_list: positionCodes.length ? positionCodes : undefined,
      brand_name: brand.brand_name || '',
      detect_only: detectOnly,   // 探测分类走轻量:节点只拿第1页分类,不全量翻页
      target_node: targetNode,
    })
    return targetNode
  } catch (e) {
    return false  // 拦截器已提示
  }
}

// 探测分类:轻量探测(detect_only),节点只拿第1页真实分类,不翻页不收岗位。
// 慢速率、单页即收工,专为保护账号——绝不像立即采集那样全量翻页。
async function detectPositions(row) {
  const node = await dispatchCompanyTask(row, [], true)
  if (node) {
    ElMessage.success(`已下发探测分类任务到 ${node}(轻量,只取分类)。完成后点「管理分类」勾选要监控的分类。`)
  }
}

// 立即采集:管理分类与采集已融合。点击先弹分类选择框(列真实分类、预勾已开的),
// 用户勾选后「保存并采集」——先把勾选写库(记忆监控分类),再按勾选的分类逐类派采集任务。
// 绝不走"全部"轨道(position_lv1=''):那样采回的岗位没有分类归属,前端无法分类。
async function collectNow(row) {
  // 复用管理分类弹框的加载逻辑,只是打开来意图是"采集",底部按钮变「保存并采集」
  await openPositionsDialog(row)
}

// 保存勾选的分类(记忆入库)后,派【一条】采集任务(不管勾了几个分类)。
// 后端把勾选的分类打包进 params.tracks,节点侧内部循环逐分类采、轨道间自动冷却,
// 任务队列里就是一行,不再是"勾N个分类=N条独立任务"。由分类弹框的「保存并采集」按钮触发。
async function saveAndCollect() {
  const row = curBrand.value
  const codes = pickedCodes.value
  if (!codes.length) {
    ElMessage.warning('请至少勾选一个分类再采集(我们按分类逐类采,不采「全部」)。')
    return
  }
  posSaving.value = true
  try {
    // 1) 先把勾选写库,作为该企业的监控分类记忆
    await setBrandPositionsWatch(row.brand_id, codes)
    // 2) 一次性下发【一条】任务,带全部勾选分类
    const node = await dispatchCompanyTask(row, codes, false)
    posDlgVisible.value = false
    await loadBrands()
    if (node) {
      ElMessage.success(`已记忆 ${codes.length} 个分类,下发 1 条采集任务到 ${node}(内部逐分类采、轨道间自动冷却)。`)
    } else {
      ElMessage.error('分类已记忆,但采集任务下发失败,请稍后重试。')
    }
  } catch (e) {
    // ElMessageBox 取消选节点会走到这里,分类已写库,不再采集
  } finally {
    posSaving.value = false
  }
}

function openAddDialog() {
  form.value = { brand_id: '', brand_name: '', note: '' }
  dlgVisible.value = true
}

// 加关注企业(只填企业,不选职类;职类靠探测后"管理分类"勾选)
async function submitAdd() {
  const brandId = extractBrandId(form.value.brand_id)
  if (!brandId) {
    ElMessage.warning('请填品牌ID或公司主页链接')
    return
  }
  // 拦住脏 brandId:含 / ? # 空格等的会让后续接口全 404 且删不掉
  if (!isValidBrandId(brandId)) {
    ElMessage.error('没能从输入里识别出有效的 brandId。请粘贴标准公司主页链接' +
      '(形如 https://www.zhipin.com/gongsi/xxxx.html),或直接填纯 brandId。')
    return
  }
  adding.value = true
  try {
    await addCompanyWatch({
      brand_id: brandId,
      brand_name: form.value.brand_name.trim(),
      note: form.value.note.trim(),
    })
    ElMessage.success('已加关注。点该企业「探测分类」采一次,再「立即采集」勾选分类并采集。')
    dlgVisible.value = false
    await loadBrands()
  } finally {
    adding.value = false
  }
}

// 打开"管理分类"弹框:拉该企业真实职类,预勾已开的
async function openPositionsDialog(row) {
  curBrand.value = row
  pickedCodes.value = (row.enabled_positions || []).map((p) => p.code)
  brandPositions.value = []
  posDlgVisible.value = true
  posLoading.value = true
  try {
    const res = await getBrandPositions(row.brand_id)
    brandPositions.value = res.items || []
  } catch (e) {
    brandPositions.value = []
  } finally {
    posLoading.value = false
  }
}

// 无细分分类:该企业探测后没有真实分类(brandPositions 空)。此时只给一个"全部"选项,
// 用哨兵 code __ALL__ 表示"采这家公司全部在招岗位"(后端/采集端认这个哨兵)。
const ALL_CODE = '__ALL__'
const isAllOnly = computed(() => !posLoading.value && brandPositions.value.length === 0)
// 弹框实际可勾的选项:有真分类列真分类;无分类给一个"全部"伪项。
const pickOptions = computed(() =>
  isAllOnly.value
    ? [{ code: ALL_CODE, name: '全部', count: 0 }]
    : brandPositions.value)

// 全选状态:全勾=true,全不勾=false,部分勾=indeterminate(半选)
const posAllChecked = computed(() =>
  brandPositions.value.length > 0 &&
  pickedCodes.value.length === brandPositions.value.length)
const posIndeterminate = computed(() =>
  pickedCodes.value.length > 0 &&
  pickedCodes.value.length < brandPositions.value.length)

// 点全选:勾上=选中全部分类 code;取消=清空
function toggleAllPositions(val) {
  pickedCodes.value = val ? brandPositions.value.map((p) => p.code) : []
}

// 保存勾选:同步该企业开启监控的职类
async function savePositions() {
  posSaving.value = true
  try {
    await setBrandPositionsWatch(curBrand.value.brand_id, pickedCodes.value)
    ElMessage.success('已更新监控分类')
    posDlgVisible.value = false
    await loadBrands()
  } finally {
    posSaving.value = false
  }
}

async function removeBrand(row) {
  await ElMessageBox.confirm(
    `取消关注「${row.brand_name || row.brand_id}」?该企业所有分类监控和变动历史里的关注都会移除(快照数据保留)。`,
    '取消关注', { type: 'warning' },
  )
  await deleteBrandWatch(row.brand_id)
  ElMessage.success('已取消关注')
  await loadBrands()
}

// 看岗位:跳到岗位专页看该企业实际在招岗位的完整信息。
// 带 brand_id/brand_name 进 query,岗位页据此加载;positionLv1 指定看哪条轨道(空=全部)。
function viewJobs(row, positionLv1 = '') {
  router.push({
    path: '/company/jobs',
    query: {
      brand_id: row.brand_id,
      brand_name: row.brand_name || '',
      position_lv1: positionLv1 || '',
    },
  })
}

// 看变动:拉该轨道的【完整变动历史】,每次采集相对上次的变动都列出来,可往回翻。
async function viewChanges(row, positionLv1 = '') {
  curWatch.value = { ...row, position_lv1: positionLv1 }
  drawerVisible.value = true
  changesLoading.value = true
  history.value = []
  try {
    const res = await getCompanyChangeHistory(row.brand_id, positionLv1 || '')
    history.value = res.history || []
  } finally {
    changesLoading.value = false
  }
}

// 抽屉标题:企业名 + 当前看的是哪条轨道(全部 / 某分类名)
const drawerTitle = computed(() => {
  const w = curWatch.value
  if (!w) return '岗位变动'
  const brand = w.brand_name || w.brand_id
  if (!w.position_lv1) return `${brand} · 全部`
  const p = (w.enabled_positions || []).find((x) => x.code === w.position_lv1)
  return `${brand} · ${p ? p.name : w.position_lv1}`
})

// 时间格式化:后端给的是 ISO(带 T,如 2026-07-15T15:54:21),换成人能看懂的
// "2026-07-15 15:54"(去掉 T 和秒)。空值显示"尚未采集"。
function fmtTime(t) {
  if (!t) return '尚未采集'
  return String(t).replace('T', ' ').slice(0, 16)
}

onMounted(() => { loadBrands(); loadNodes() })
</script>

<template>
  <div class="page">
    <div class="page-title">企业监控</div>

    <div class="card table-card">
      <div class="card-head">
        <span class="card-title">关注的企业</span>
        <div class="head-actions">
          <span class="status-word">共 {{ brands.length }} 个关注企业</span>
          <el-button :icon="Refresh" circle size="small" @click="loadBrands" />
          <el-button type="primary" :icon="Plus" size="small" @click="openAddDialog">
            加关注
          </el-button>
        </div>
      </div>

      <el-table v-loading="loading" :data="brands" style="width: 100%">
        <el-table-column label="企业" min-width="180">
          <template #default="{ row }">
            <div class="brand-cell">
              <span class="brand-name">{{ row.brand_name || '(未采集,名称待回填)' }}</span>
              <span class="brand-id">{{ row.brand_id }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="监控的分类" min-width="200">
          <template #default="{ row }">
            <div v-if="row.enabled_positions && row.enabled_positions.length" class="pos-tags">
              <el-tag v-for="p in row.enabled_positions" :key="p.code"
                size="small" type="warning" effect="plain"
                class="pos-tag" @click="viewChanges(row, p.code)">
                {{ p.name }}
              </el-tag>
            </div>
            <span v-else class="muted-text">未开分类监控,点「立即采集」勾选分类</span>
          </template>
        </el-table-column>
        <el-table-column label="目前岗位数" width="96" align="center">
          <template #default="{ row }">
            <span class="job-count">{{ row.last_job_count || 0 }}</span>
          </template>
        </el-table-column>
        <el-table-column label="最近采集" width="150">
          <template #default="{ row }">
            <span class="muted-text">{{ fmtTime(row.last_collect_at) }}</span>
          </template>
        </el-table-column>
        <!-- 操作列:图标按钮+tooltip,鼠标悬停看文字说明,列宽比文字按钮省一半 -->
        <el-table-column label="操作" width="196" align="right">
          <template #default="{ row }">
            <el-tooltip content="探测分类" placement="top">
              <el-button link type="warning" :icon="Search" @click="detectPositions(row)" />
            </el-tooltip>
            <el-tooltip content="立即采集" placement="top">
              <el-button link type="success" :icon="Promotion" @click="collectNow(row)" />
            </el-tooltip>
            <el-tooltip content="看岗位" placement="top">
              <el-button link type="primary" :icon="Briefcase" @click="viewJobs(row, '')" />
            </el-tooltip>
            <el-tooltip content="变动历史" placement="top">
              <el-button link type="info" :icon="Tickets" @click="viewChanges(row, '')" />
            </el-tooltip>
            <el-tooltip content="移除关注" placement="top">
              <el-button link type="danger" :icon="Delete" @click="removeBrand(row)" />
            </el-tooltip>
          </template>
        </el-table-column>
        <template #empty>
          <div class="empty">还没关注任何企业。点右上「加关注」,粘贴公司主页链接即可。</div>
        </template>
      </el-table>
    </div>

    <!-- 加关注对话框(只填企业,职类靠探测后勾选) -->
    <el-dialog v-model="dlgVisible" title="加关注企业" width="480px">
      <el-form label-width="88px">
        <el-form-item label="公司链接/ID">
          <el-input v-model="form.brand_id" type="textarea" :rows="2"
            placeholder="整段粘贴公司主页链接即可(带 ?ka=... 也行),或直接填 brandId" />
          <div class="form-tip">
            <template v-if="form.brand_id.trim()">
              <span v-if="detectedBrandId">
                识别到 brandId:<span class="detected-id">{{ detectedBrandId }}</span>
                <span class="detected-hint">(核对一下,末尾 ~~ 之类是 id 的一部分,别漏)</span>
              </span>
              <span v-else class="detected-fail">没识别出 brandId,请检查粘贴内容</span>
            </template>
            <span v-else>可整段粘贴,自动识别其中的 brandId。</span>
          </div>
        </el-form-item>
        <el-form-item label="企业名">
          <el-input v-model="form.brand_name" placeholder="可留空,采集后自动回填" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="form.note" placeholder="可选,如'重点竞对'" />
        </el-form-item>
      </el-form>
      <div class="form-tip" style="margin: 0 0 8px 12px;">
        加完在列表点「探测分类」采一次,再「立即采集」勾选要监控的真实分类并采集。
      </div>
      <template #footer>
        <el-button @click="dlgVisible = false">取消</el-button>
        <el-button type="primary" :loading="adding" @click="submitAdd">加关注</el-button>
      </template>
    </el-dialog>

    <!-- 分类选择对话框:管理分类与采集已融合。勾选=要监控并采集的分类,
         保存即记忆入库,再按勾选的分类逐类派采集任务。 -->
    <el-dialog v-model="posDlgVisible" width="460px"
      :title="curBrand ? `选择分类并采集 · ${curBrand.brand_name || curBrand.brand_id}` : '选择分类并采集'">
      <div v-loading="posLoading">
        <el-empty v-if="posLoading" description="加载中..." :image-size="0" />
        <template v-else>
          <div class="form-tip" style="margin-bottom: 10px;">
            <template v-if="isAllOnly">
              该企业没有细分职位分类,采「全部」在招岗位(整体一条监控轨道)。
            </template>
            <template v-else>
              勾上的分类会记忆为监控轨道并各派一条采集任务;逐类采、任务间自动冷却。
            </template>
          </div>
          <!-- 有真分类才显示"全选";无分类只有"全部"一项,不需要全选 -->
          <el-checkbox v-if="!isAllOnly" :model-value="posAllChecked"
            :indeterminate="posIndeterminate"
            class="pos-check pos-all" @change="toggleAllPositions">
            全选 <span class="pos-count">({{ brandPositions.length }} 个分类)</span>
          </el-checkbox>
          <el-checkbox-group v-model="pickedCodes">
            <el-checkbox v-for="p in pickOptions" :key="p.code" :value="p.code"
              class="pos-check">
              {{ p.name }}
            </el-checkbox>
          </el-checkbox-group>
        </template>
      </div>
      <template #footer>
        <el-button @click="posDlgVisible = false">取消</el-button>
        <!-- 只记忆不采集:仅写库勾选,不派任务(想改监控范围但暂不采时用) -->
        <el-button :loading="posSaving" @click="savePositions">仅保存</el-button>
        <el-button type="primary" :loading="posSaving"
          @click="saveAndCollect">保存并采集</el-button>
      </template>
    </el-dialog>

    <!-- 变动历史抽屉:完整历史,每次采集相对上次的变动折叠成一条,最新在前,可往回翻 -->
    <el-drawer v-model="drawerVisible" size="560px" :title="drawerTitle" destroy-on-close>
      <div v-loading="changesLoading">
        <el-empty v-if="!history.length"
          description="还没有变动历史。至少采集两次后,才会有每次相对上次的变动可看。" />
        <template v-else>
          <div class="tip">共 {{ history.length }} 次变动,最新在最上面。</div>
          <el-collapse :model-value="[history[0].cur_batch]">
            <el-collapse-item v-for="h in history" :key="h.cur_batch" :name="h.cur_batch">
              <!-- 折叠标题:这次采集时间 + 三类变动数量摘要 -->
              <template #title>
                <div class="hist-title">
                  <span class="hist-time">{{ fmtTime(h.cur_time) }}</span>
                  <span class="hist-badges">
                    <span class="hb added">+{{ h.added.length }}</span>
                    <span class="hb removed">-{{ h.removed.length }}</span>
                    <span class="hb changed">~{{ h.changed.length }}</span>
                  </span>
                </div>
              </template>
              <CompanyChanges :changes="h" />
            </el-collapse-item>
          </el-collapse>
        </template>
      </div>
    </el-drawer>
  </div>
</template>

<style src="./page.css"></style>
<style scoped>
.brand-cell { display: flex; flex-direction: column; gap: 2px; }
.brand-name { font-size: 13px; color: #303133; font-weight: 500; }
.brand-id { font-size: 11px; color: #c0c4cc; font-family: monospace; }
.job-count { font-size: 14px; font-weight: 600; color: #303133; }
.muted-text { font-size: 12px; color: #909399; }
.form-tip { font-size: 12px; color: #a8abb2; margin-top: 4px; line-height: 1.4; }
.job-line {
  display: flex; justify-content: space-between; align-items: center;
  padding: 6px 10px; border-radius: 6px; margin-bottom: 4px;
}
.job-line:hover { background: #f7f8fa; }
.job-line .job-name { font-size: 13px; color: #303133; }
.job-line .job-meta { font-size: 12px; color: #909399; }
.pos-tags { display: flex; flex-wrap: wrap; gap: 4px; }
.pos-tag { cursor: pointer; }
.pos-check { display: block; margin-bottom: 6px; }
.pos-all { margin-bottom: 8px; padding-bottom: 8px; border-bottom: 1px solid #ebeef5; }
.pos-count { color: #909399; font-size: 12px; }
.detected-id { font-family: monospace; color: #67c23a; font-weight: 600; }
.detected-hint { color: #c0c4cc; margin-left: 4px; }
.detected-fail { color: #f56c6c; }
.tip { font-size: 12px; color: #909399; margin-bottom: 10px; }
/* 变动历史折叠标题:时间在左,三类变动数量徽标在右 */
.hist-title {
  display: flex; align-items: center; justify-content: space-between;
  width: 100%; padding-right: 10px;
}
.hist-time { font-size: 13px; color: #303133; font-weight: 500; }
.hist-badges { display: flex; gap: 6px; }
.hb {
  font-size: 11px; border-radius: 8px; padding: 1px 7px; font-weight: 600;
}
.hb.added { color: #16a34a; background: #f0fdf4; }
.hb.removed { color: #dc2626; background: #fef2f2; }
.hb.changed { color: #d97706; background: #fffbeb; }
</style>
