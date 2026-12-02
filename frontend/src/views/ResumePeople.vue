<script setup>
// 人员页：同步人员、上传 PDF、AI 总结、预览简历
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useLatestRequest } from '../composables/useLatestRequest'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Loading, Upload, View, Delete, Tickets,
  Search, MoreFilled, CircleCheck, CircleClose,
  Refresh, Plus, Checked, Bell, Download, ArrowDown,
} from '@element-plus/icons-vue'
import {
  syncFeishu, syncRealNames, getPersons, uploadResume,
  fetchResumeBlob, createPerson, deletePerson, getPersonIds,
  getResumeSummary, batchSummary, summaryAll,
  clearSummaryQueue, resetAllSummaries,
  setPersonDisabled,
  getLeakChecksByPerson, recheckLeak,
  checkPersonName,
  downloadImportTemplate, importPreview, importConfirm,
} from '../api'
import MatchDialog from '../components/MatchDialog.vue'
import { resumeSummaryState } from '../resume-summary'

const route = useRoute()
const router = useRouter()

// —— 泄密校验结果弹窗 ——
const leakDialog = ref(false)
const leakLoading = ref(false)
const leakPerson = ref({ id: 0, name: '' })
const leakItems = ref([])       // 这个人所有关联的校验结果,每人可能多个 geek_id

// —— 找采集关联对话框 ——
const matchDialog = ref(false)
const matchPerson = ref({ id: 0, name: '' })
function handleMatch(row) {
  matchPerson.value = { id: row.id, name: row.name || '' }
  matchDialog.value = true
}
// 查看关联的采集候选人完整信息:跳到数据页并按 geek_id 定位打开
function handleViewCandidate({ geek_id }) {
  matchDialog.value = false
  router.push({ name: 'data', query: { geek_id, detail: 1 } })
}

const requestLatest = useLatestRequest()
const list = ref([])
const total = ref(0)
const loading = ref(false)
const syncing = ref(false)
const syncingNames = ref(false)   // 补充法定姓名的 loading 态
const uploadingId = ref(0)   // 正在上传的人员 id,禁用其按钮
const selectedIds = ref([])  // 表格多选选中的人员 id(当前页勾选),批量总结用
const allSelectedIds = ref([])  // "选中全部筛选结果"时的跨页全部 id;非全选态为空
const batchSummaryLoading = ref(false)  // 批量总结请求中
const allSummaryLoading = ref(false)  // 全部总结请求中
const clearingSummary = ref(false)  // 终止总结请求中
const resettingSummaries = ref(false)  // 永久清除全部总结数据请求中
// 是否处于"跨页全选"态:allSelectedIds 有值即为全选
const allSelected = computed(() => allSelectedIds.value.length > 0)
// 实际参与批量操作的 id:全选态用跨页全部,否则用当前页勾选
const effectiveIds = computed(() =>
  allSelected.value ? allSelectedIds.value : selectedIds.value)
const summaryRunning = computed(() => list.value.some(p => p.resume_summary_status === 'pending'))
const filter = ref({ q: '', linked: '', emp: '' })
const page = ref(1)
const size = ref(10)

// —— 手动添加人员对话框 ——
const addDialog = ref(false)
const adding = ref(false)
const addForm = ref({ name: '', real_name: '', mobile: '', email: '' })
// 花名实时查重态:idle(未查)/checking(查中)/ok(可用)/taken(已占用)
const nameCheck = ref({ status: 'idle', checked: '' })
let nameCheckTimer = null   // 防抖定时器句柄

// —— 批量导入对话框 ——
const importDialog = ref(false)
const importParsing = ref(false)     // 解析中
const importing = ref(false)         // 确认导入中
const importRows = ref([])           // 预览行(每行带 status/reason)
const importPicked = ref([])         // 用户勾选要导入的行(el-table selection)
const importFileName = ref('')       // 已选文件名(展示)
// 可导入的行(status===ok)才允许勾选并计数
const importableRows = computed(() => importRows.value.filter((r) => r.status === 'ok'))

// —— AI 总结结果对话框 ——
const summaryDialog = ref(false)
const summaryLoading = ref(false)
const summaryPerson = ref(null)
const summaryData = ref({ summary_status: 'none', fields: [], summary: {} })



async function loadList(silent = false, options = {}) {
  if (!silent) loading.value = true
  try {
    const params = { q: filter.value.q, page: page.value, size: size.value }
    // 已绑定采集筛选:已绑传 true,未绑传 false,全部不传该参数
    if (filter.value.linked === 'yes') params.linked = true
    else if (filter.value.linked === 'no') params.linked = false
    // 在职状态筛选:active/left,全部不传
    if (filter.value.emp) params.emp = filter.value.emp
    await requestLatest(requestOptions => getPersons(params, {
      ...requestOptions, silent,
      signal: options.signal ? AbortSignal.any([options.signal, requestOptions.signal]) : requestOptions.signal,
    }), data => {
      list.value = data.items
      total.value = data.total
    }, () => { loading.value = false })
  } catch (e) {
    // 拦截器已提示
  }
}

// 从关联跳转来:带 person_id 就只拉那一条并高亮定位
async function locateFromQuery() {
  const pid = route.query.person_id
  if (!pid) return false
  loading.value = true
  try {
    const data = await getPersons({ person_id: pid, page: 1, size: 1 })
    list.value = data.items
    total.value = data.total
    if (!data.items.length) ElMessage.warning('该人员已不在库中')
  } catch (e) {
    // 拦截器已提示
  } finally {
    loading.value = false
  }
  router.replace({ query: {} })   // 清掉 query,避免反复触发
  return true
}

// 从飞书拉人员入库
async function handleSync() {
  syncing.value = true
  try {
    const res = await syncFeishu()
    if (res.success) {
      ElMessage.success(`${res.message},共 ${res.synced} 人`)
      page.value = 1
      await loadList()
    } else {
      ElMessage.error(res.message)
    }
  } catch (e) {
    // 拦截器已提示
  } finally {
    syncing.value = false
  }
}

// 从飞书人事补充法定姓名(增量,只补缺真名的在职员工)
async function handleSyncNames() {
  syncingNames.value = true
  try {
    const res = await syncRealNames()
    if (res.success) {
      ElMessage.success(res.message)
      await loadList()
    } else {
      ElMessage.error(res.message)
    }
  } catch (e) {
    // 拦截器已提示
  } finally {
    syncingNames.value = false
  }
}

// 打开手动添加对话框
function openAdd() {
  addForm.value = { name: '', real_name: '', mobile: '', email: '' }
  nameCheck.value = { status: 'idle', checked: '' }
  if (nameCheckTimer) { clearTimeout(nameCheckTimer); nameCheckTimer = null }
  addDialog.value = true
}

// 花名输入:防抖 500ms,停止输入后才查重(避免每敲一键就打一次接口)。
// 每次输入先取消上一个待执行的定时器,重新计时——这就是防抖的核心。
function onNameInput() {
  if (nameCheckTimer) clearTimeout(nameCheckTimer)
  const name = (addForm.value.name || '').trim()
  if (!name) {
    nameCheck.value = { status: 'idle', checked: '' }
    return
  }
  // 输入变化后先回到"查中",给用户即时反馈,真正的请求延后到停敲 500ms
  nameCheck.value = { status: 'checking', checked: '' }
  nameCheckTimer = setTimeout(() => doCheckName(name), 500)
}

// 真正发起查重。用 checked 记录本次查的花名,回来时若花名已被改动则丢弃结果
// (防抖 + 竞态双保险:慢响应回来时不覆盖更新的输入状态)。
async function doCheckName(name) {
  try {
    const res = await checkPersonName(name)
    if ((addForm.value.name || '').trim() !== name) return  // 输入已变,作废
    nameCheck.value = {
      status: res.exists ? 'taken' : 'ok',
      checked: name,
    }
  } catch (e) {
    // 查重失败不阻断,回到 idle;提交时后端 409 仍会兜底拦截
    if ((addForm.value.name || '').trim() === name) {
      nameCheck.value = { status: 'idle', checked: '' }
    }
  }
}

// 提交手动添加。花名(name)和真实姓名(real_name)都必填。
async function submitAdd() {
  const name = (addForm.value.name || '').trim()
  const realName = (addForm.value.real_name || '').trim()
  if (!name) {
    ElMessage.warning('请填写花名')
    return
  }
  // 花名已被占用:直接拦下,不提交(后端还有 409 兜底)
  if (nameCheck.value.status === 'taken' && nameCheck.value.checked === name) {
    ElMessage.error(`花名「${name}」已存在,换一个吧`)
    return
  }
  if (!realName) {
    ElMessage.warning('请填写真实姓名')
    return
  }
  adding.value = true
  try {
    await createPerson({
      name,
      real_name: realName,
      mobile: (addForm.value.mobile || '').trim(),
      email: (addForm.value.email || '').trim(),
    })
    ElMessage.success('已添加')
    addDialog.value = false
    page.value = 1
    await loadList()
  } catch (e) {
    // 拦截器已提示
  } finally {
    adding.value = false
  }
}

// —— 批量导入 ——
function openImport() {
  importRows.value = []
  importPicked.value = []
  importFileName.value = ''
  importDialog.value = true
}

// 下载 Excel 模板
async function handleDownloadTemplate() {
  try {
    const blob = await downloadImportTemplate()
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = '人员导入模板.xlsx'
    a.click()
    setTimeout(() => URL.revokeObjectURL(url), 8000)
  } catch (e) {
    // 拦截器已提示
  }
}

// 选中文件即上传解析预览(el-upload 的 http-request 钩子,不走默认上传)
async function handleImportFile(opt) {
  const file = opt.file
  importFileName.value = file.name
  importParsing.value = true
  importRows.value = []
  importPicked.value = []
  try {
    const fd = new FormData()
    fd.append('file', file)
    const res = await importPreview(fd)
    importRows.value = res.rows || []
    if (!res.total) {
      ElMessage.warning('文件里没有解析到数据行')
    } else {
      ElMessage.success(`解析到 ${res.total} 行,其中 ${res.importable} 行可导入`)
    }
  } catch (e) {
    // 拦截器已提示
  } finally {
    importParsing.value = false
  }
}

// el-table 行是否可勾选:只有 status===ok 的行能选(缺必填/重复/已存在的禁选)
function importRowSelectable(row) {
  return row.status === 'ok'
}

// 确认导入勾选的行
async function submitImport() {
  if (!importPicked.value.length) {
    ElMessage.warning('请勾选要导入的行')
    return
  }
  importing.value = true
  try {
    const rows = importPicked.value.map((r) => ({
      name: r.name, real_name: r.real_name,
      mobile: r.mobile, email: r.email,
    }))
    const res = await importConfirm(rows)
    ElMessage.success(res.message || '导入完成')
    importDialog.value = false
    page.value = 1
    await loadList()
  } catch (e) {
    // 拦截器已提示
  } finally {
    importing.value = false
  }
}

// 导入预览行状态 -> 中文标签配色
const IMPORT_STATUS = {
  ok: { text: '可导入', type: 'success' },
  missing: { text: '缺必填', type: 'info' },
  repeat: { text: '文件内重复', type: 'warning' },
  dup: { text: '花名已存在', type: 'danger' },
}
const importStatusTag = (s) => IMPORT_STATUS[s] || { text: s, type: 'info' }

// 删除人员(飞书同步的人删了下次同步会回来,弹窗提示)
async function handleDelete(row) {
  const isFeishu = row.source === 'feishu'
  const feishuNote = isFeishu ? '(该人来自飞书,删除后下次同步仍会回来)' : ''
  // 三次确认:措辞逐级加重,三次都点"继续/删除"才真正删除,任一取消即中止
  const steps = [
    { msg: `确定要删除「${row.name}」吗?${feishuNote}`, btn: '继续' },
    { msg: `删除后该人员及其简历、总结结果将一并移除,且不可恢复。仍要删除?`, btn: '继续' },
    { msg: `最后确认:真的删除「${row.name}」?此操作无法撤销。`, btn: '确认删除' },
  ]
  for (const s of steps) {
    try {
      await ElMessageBox.confirm(s.msg, '删除确认', {
        type: 'warning', confirmButtonText: s.btn, cancelButtonText: '取消',
      })
    } catch {
      return  // 任一步取消即中止,不删除
    }
  }
  try {
    await deletePerson(row.id)
    ElMessage.success('已删除')
    await loadList()
  } catch (e) {
    // 拦截器已提示
  }
}


// 上传前校验:仅 PDF
function beforeUpload(file) {
  const ok = file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf')
  if (!ok) ElMessage.error('仅支持 PDF 文件')
  return ok
}

// 上传原始 PDF，完成后由用户加入 AI 总结队列
async function doUpload(personId, file) {
  uploadingId.value = personId
  try {
    const fd = new FormData()
    fd.append('file', file)
    const res = await uploadResume(personId, fd)
    if (res.success) {
      ElMessage.success(res.message)
      await loadList()   // 刷新待总结状态
    } else {
      ElMessage.error(res.message)
    }
  } catch (e) {
    // 拦截器已提示
  } finally {
    uploadingId.value = 0
  }
}

// el-upload 的 http-request 钩子
function onUploadRequest(option, personId) {
  doUpload(personId, option.file)
}

// 表格多选变化:手动改动勾选就退出"跨页全选"态(否则两套选择会打架)
function onSelectionChange(rows) {
  selectedIds.value = rows.map((r) => r.id)
  if (allSelected.value) allSelectedIds.value = []
}

// 选中/取消"全部筛选结果"(跨页 total 人):再点一次取消回到当前页勾选
async function selectAllFiltered() {
  if (allSelected.value) { allSelectedIds.value = []; return }
  try {
    const params = {}
    if (filter.value.q) params.q = filter.value.q
    if (filter.value.linked === 'yes') params.linked = true
    else if (filter.value.linked === 'no') params.linked = false
    if (filter.value.emp) params.emp = filter.value.emp
    const res = await getPersonIds(params)
    allSelectedIds.value = res.ids || []
    if (!allSelectedIds.value.length) ElMessage.warning('没有符合条件的人员')
  } catch (e) {
    // 拦截器已提示
  }
}

// 批量总结:同上,跳过逻辑(无 PDF/已在队列/已总结)全在后端。单选 = 重新总结。
async function handleBatchSummary() {
  const ids = effectiveIds.value
  if (!ids.length) { ElMessage.info('请先勾选人员，或在「更多」中总结全库待处理简历'); return }
  const force = ids.length === 1
  batchSummaryLoading.value = true
  try {
    const res = await batchSummary(ids, force)
    if (res.success) {
      ElMessage.success(`已加入总结 ${res.enqueued} 人,跳过 ${res.skipped} 人,当前队列 ${res.queue_size}`)
      await loadList()
    } else {
      ElMessage.error(res.message)
    }
  } catch (e) {
    // 拦截器已提示
  } finally {
    batchSummaryLoading.value = false
  }
}

// 全部总结:全库有 PDF 未总结的人一次性入队。总结队列消费完即 idle,过段时间再点一次即可。
async function handleSummaryAll() {
  try {
    await ElMessageBox.confirm(
      '将把【全库】所有"有 PDF 但尚未总结"的人一次性加入总结队列(不限当前选中和分页)。'
      + 'PDF 会发送到配置的 AI 服务，队列处理完自动停止。确定？',
      '全部总结', { type: 'info', confirmButtonText: '开始', cancelButtonText: '取消' },
    )
  } catch { return }
  allSummaryLoading.value = true
  try {
    const res = await summaryAll()
    ElMessage.success(res.message || '已下发')
    await loadList()
  } catch (e) {
    // 拦截器已提示
  } finally {
    allSummaryLoading.value = false
  }
}

// 终止总结:同上,清空总结队列里还没开始的任务
async function handleClearSummary() {
  try {
    await ElMessageBox.confirm(
      '将终止「全部」总结任务:清空整条总结队列里还没开始的任务(不分是否选中),'
      + '正在总结的那一份会跑完。确定终止?',
      '终止全部总结', { type: 'warning' },
    )
  } catch { return }
  clearingSummary.value = true
  try {
    const res = await clearSummaryQueue()
    ElMessage.success(res.message || '已终止')
    await loadList()
  } catch (e) {
    // 拦截器已提示
  } finally {
    clearingSummary.value = false
  }
}

// 清除全部总结:删除全库结构化总结 JSON，并把人员退回“待总结”。
// 后端会同时作废正在调用外部服务的旧任务结果，避免请求返回后把已清数据写回来。
async function handleResetAllSummaries() {
  try {
    await ElMessageBox.confirm(
      '这会永久删除【全库】所有 AI 总结结果，并终止等待中的总结任务。'
      + '人员会统一变为“待总结”；正在调用外部服务的请求无法撤回，'
      + '但其返回结果会被作废、不再写入。原始 PDF 和历史数据不会删除。确定继续？',
      '清除全部总结', {
        type: 'error',
        confirmButtonText: '确认清除',
        cancelButtonText: '取消',
      },
    )
  } catch { return }
  resettingSummaries.value = true
  try {
    const res = await resetAllSummaries()
    ElMessage.success({ message: res.message || '全部总结已清除', duration: 6000 })
    await loadList()
  } catch (e) {
    // 拦截器已提示
  } finally {
    resettingSummaries.value = false
  }
}

// 查看 AI 总结结果:打开卡片弹窗
async function handleViewSummary(row) {
  summaryPerson.value = row
  summaryDialog.value = true
  summaryLoading.value = true
  try {
    summaryData.value = await getResumeSummary(row.id)
  } catch (e) {
    // 拦截器已提示
  } finally {
    summaryLoading.value = false
  }
}

// 打开泄密校验结果弹窗:拉该人员所有关联(可能多个 geek_id)的校验记录
async function handleLeakCheck(row) {
  leakPerson.value = { id: row.id, name: row.name || '' }
  leakDialog.value = true
  leakLoading.value = true
  leakItems.value = []
  try {
    // 拦截器已剥离一层,返回值直接是响应体
    const res = await getLeakChecksByPerson(row.id)
    leakItems.value = res.items || []
  } catch (e) {
    // 拦截器已提示
  } finally {
    leakLoading.value = false
  }
}

// 手动重新校验某一条:重置为 pending 并重新入队
async function handleRecheck(item) {
  try {
    await recheckLeak({ geek_id: item.geek_id, person_id: item.person_id })
    ElMessage.success('已重新入队校验,稍后刷新看结果')
    // 刷新本条,不重拉整个弹窗
    item.status = 'pending'
    item.verdict = ''
    item.hits = []
    item.reason = ''
  } catch (e) {
    // 拦截器已提示
  }
}

// 「更多」下拉的命令分发:cmd 是动作名,row 是当前行
function onMoreCommand(cmd, row) {
  if (cmd === 'summary') handleViewSummary(row)
  else if (cmd === 'preview') handlePreview(row.id)
  else if (cmd === 'match') handleMatch(row)
  else if (cmd === 'leak') handleLeakCheck(row)
  else if (cmd === 'toggleDisabled') handleToggleDisabled(row)
  else if (cmd === 'delete') handleDelete(row)
}

// 启用/禁用人员:禁用的人(测试账号等)不进简历匹配和采集台数据匹配
async function handleToggleDisabled(row) {
  const toDisable = !row.disabled
  const tip = toDisable
    ? `禁用「${row.name}」?禁用后 TA 不再参与简历匹配和采集台数据匹配。`
    : `重新启用「${row.name}」?TA 将恢复参与匹配。`
  try {
    await ElMessageBox.confirm(tip, toDisable ? '禁用确认' : '启用确认',
      { type: 'warning', confirmButtonText: toDisable ? '禁用' : '启用' })
  } catch {
    return
  }
  try {
    await setPersonDisabled(row.id, toDisable)
    row.disabled = toDisable   // 本地即时反映,不用整表刷新
    ElMessage.success(toDisable ? '已禁用' : '已启用')
  } catch (e) {
    // 拦截器已提示
  }
}

// 固定字段取值(单值),供模板显示
function summaryVal(key) {
  return summaryData.value.summary?.[key]
}
// 判断某固定字段是否有内容
function summaryHas(key) {
  const v = summaryVal(key)
  return !!(v && String(v).trim())
}
// 其余内容:AI 按简历自身标题分出的段 [{title, items[]}]
const summarySections = computed(() => {
  const secs = summaryData.value.summary?.sections
  return Array.isArray(secs) ? secs : []
})

// 预览简历:拉 blob 本地开窗(接口需鉴权,不能直接开 URL)
async function handlePreview(personId) {
  try {
    const blob = await fetchResumeBlob(personId)
    const url = URL.createObjectURL(blob)
    window.open(url, '_blank')
    // 稍后回收,给浏览器打开的时间
    setTimeout(() => URL.revokeObjectURL(url), 60000)
  } catch (e) {
    // 拦截器已提示
  }
}

function doFilter() {
  page.value = 1
  loadList()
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

function comboText(row) { return resumeSummaryState(row).text }
function comboType(row) { return resumeSummaryState(row).type }
function comboBusy(row) { return row.resume_summary_status === 'pending' }

onMounted(async () => {
  if (!(await locateFromQuery())) loadList()
})
onUnmounted(() => {
  if (nameCheckTimer) clearTimeout(nameCheckTimer)  // 清花名查重防抖定时器
})
</script>

<template>
  <div class="content-inner data-page">
    <section class="card table-card">
      <div class="card-head">
        <div class="people-heading"><span class="card-title">人员</span><span class="count-badge">{{ total }} 人</span></div>
        <div class="toolbar-actions">
          <el-button type="primary" :icon="Refresh" :loading="syncing"
            @click="handleSync">从飞书同步</el-button>
          <el-button :icon="Plus" @click="openAdd">添加人员</el-button>
          <el-dropdown trigger="click">
            <el-button :loading="syncingNames || allSummaryLoading || resettingSummaries">更多<el-icon class="more-arrow"><ArrowDown /></el-icon></el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item :disabled="syncingNames" @click="handleSyncNames">补充真实姓名</el-dropdown-item>
                <el-dropdown-item @click="openImport">批量导入</el-dropdown-item>
                <el-dropdown-item :disabled="allSummaryLoading" @click="handleSummaryAll">总结全库待处理简历</el-dropdown-item>
                <el-dropdown-item divided class="danger-item" :disabled="resettingSummaries" @click="handleResetAllSummaries">清除全部总结</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </div>

      <!-- 常用操作常驻，维护与全库操作收进更多菜单。 -->
      <div class="toolbar">
        <!-- @submit.prevent:拦掉原生表单提交,回车只走 @keyup.enter 搜索,不刷新整页 -->
        <el-form :inline="true" :model="filter" class="toolbar-filter" @submit.prevent>
          <el-form-item label="搜索">
            <el-input v-model="filter.q" clearable placeholder="姓名/手机"
              class="people-search" @keyup.enter="doFilter">
              <template #suffix><el-button class="search-action" text :icon="Search" title="搜索人员" aria-label="搜索人员" @click="doFilter" /></template>
            </el-input>
          </el-form-item>
          <!-- 采集:是否已关联到采集候选人,选完即刷新 -->
          <el-form-item label="采集">
            <el-select v-model="filter.linked" placeholder="全部" style="width: 110px" @change="doFilter">
              <el-option label="全部" value="" />
              <el-option label="已绑定" value="yes" />
              <el-option label="未绑定" value="no" />
            </el-select>
          </el-form-item>
          <!-- 在职状态:飞书同步判定,active 在职 / left 离职(通讯录已移除) -->
          <el-form-item label="在职">
            <el-select v-model="filter.emp" placeholder="全部" style="width: 110px" @change="doFilter">
              <el-option label="全部" value="" />
              <el-option label="在职" value="active" />
              <el-option label="离职" value="left" />
            </el-select>
          </el-form-item>
        </el-form>

      </div>

      <!-- 仅选择人员或有当前页任务时显示批量操作。 -->
      <div v-if="effectiveIds.length || summaryRunning || batchSummaryLoading" class="batch-bar" :class="{ 'has-sel': effectiveIds.length }">
        <div v-if="effectiveIds.length || batchSummaryLoading" class="batch-left">
          <!-- 已选计数 + 跨页全选 -->
          <span class="sel-info">
            <template v-if="effectiveIds.length">
              已选 <b>{{ effectiveIds.length }}</b> 人
            </template>
            <el-button v-if="selectedIds.length || allSelected" link type="primary"
              class="sel-all-btn" @click="selectAllFiltered">
              {{ allSelected ? '取消全选' : `选中全部 ${total} 人` }}
            </el-button>
          </span>
          <el-button :loading="batchSummaryLoading" @click="handleBatchSummary">AI 总结</el-button>
        </div>
        <!-- 终止总结:只在有任务在跑时出现,一键清空整条队列里还没开始的任务(全部,不分选中) -->
        <div v-if="summaryRunning" class="batch-right">
          <el-button v-if="summaryRunning" type="danger" plain :icon="CircleClose"
            :loading="clearingSummary" @click="handleClearSummary">终止总结</el-button>
        </div>
      </div>

      <div class="table-wrap" v-loading="loading">
        <el-table :data="list" stripe style="width: 100%" row-key="id"
          @selection-change="onSelectionChange">
          <el-table-column type="selection" width="46" />
          <el-table-column label="花名" width="130">
            <template #default="{ row }">
              <span :class="{ 'name-disabled': row.disabled }">{{ row.name }}</span>
              <!-- 禁用的人打个灰标,一眼可辨(测试账号等,不参与匹配) -->
              <el-tag v-if="row.disabled" size="small" type="info" effect="plain"
                class="disabled-tag">禁用</el-tag>
            </template>
          </el-table-column>
          <!-- 真名由后端脱敏(只返回首字+星号),前端直接展示;没补到就显示占位 -->
          <el-table-column label="真实姓名" width="110">
            <template #default="{ row }">
              <span v-if="row.real_name">{{ row.real_name }}</span>
              <span v-else class="no-realname">未补充</span>
            </template>
          </el-table-column>
          <!-- 部门:飞书同步时按部门 id 翻译成名称,一人多部门逗号连接 -->
          <el-table-column label="部门" min-width="150" show-overflow-tooltip>
            <template #default="{ row }">
              <span v-if="row.department">{{ row.department }}</span>
              <span v-else class="no-realname">-</span>
            </template>
          </el-table-column>
          <el-table-column label="在职" width="80" align="center">
            <template #default="{ row }">
              <!-- 离职=通讯录已移除,红标提示;在职=绿标。仅展示,不做任何处置 -->
              <el-tag size="small" effect="light"
                :type="row.employment_status === 'left' ? 'danger' : 'success'">
                {{ row.employment_status === 'left' ? '离职' : '在职' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="来源" width="90" align="center">
            <template #default="{ row }">
              <el-tag size="small" :type="row.source === 'manual' ? 'warning' : 'info'"
                effect="plain">
                {{ row.source === 'manual' ? '手动' : '飞书' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="手机" width="160">
            <template #default="{ row }">{{ row.mobile || '-' }}</template>
          </el-table-column>
          <el-table-column prop="email" label="邮箱" min-width="220"
            show-overflow-tooltip />
          <el-table-column label="状态" width="150" align="center">
            <template #default="{ row }">
              <!-- AI 总结状态 -->
              <el-tag :type="comboType(row)" size="small" effect="light">
                <el-icon v-if="comboBusy(row)" class="is-loading"
                  style="vertical-align: -2px; margin-right: 2px"><Loading /></el-icon>
                {{ comboText(row) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="130" align="center" fixed="right">
            <template #default="{ row }">
              <div class="op-icons">
                <!-- 总结统一走顶部批量按钮,这里只留上传 -->
                <el-tooltip :content="row.resume_file ? '重新上传' : '上传简历'" placement="top" :show-after="600">
                  <el-upload
                    :show-file-list="false"
                    :before-upload="beforeUpload"
                    :http-request="(opt) => onUploadRequest(opt, row.id)"
                    accept="application/pdf"
                    style="display: inline-block"
                  >
                    <el-button size="small" circle
                      :type="row.resume_file ? 'success' : 'primary'"
                      :loading="uploadingId === row.id" :icon="Upload" />
                  </el-upload>
                </el-tooltip>
                <!-- 其余操作收进"更多"下拉:外面图标,里面文字 -->
                <el-dropdown trigger="click" @command="(cmd) => onMoreCommand(cmd, row)">
                  <el-button size="small" circle :icon="MoreFilled" />
                  <template #dropdown>
                    <el-dropdown-menu>
                      <el-dropdown-item command="summary" :icon="Tickets"
                        :disabled="row.resume_summary_status !== 'ok'">查看总结</el-dropdown-item>
                      <el-dropdown-item command="preview" :icon="View"
                        :disabled="!row.resume_file">预览简历</el-dropdown-item>
                      <el-dropdown-item command="match" :icon="Search"
                        :disabled="row.disabled">找采集关联</el-dropdown-item>
                      <el-dropdown-item command="leak" :icon="Checked">校验结果</el-dropdown-item>
                      <el-dropdown-item command="toggleDisabled" :icon="row.disabled ? CircleCheck : CircleClose"
                        divided>{{ row.disabled ? '启用' : '禁用' }}</el-dropdown-item>
                      <el-dropdown-item command="delete" :icon="Delete"
                        class="danger-item">删除</el-dropdown-item>
                    </el-dropdown-menu>
                  </template>
                </el-dropdown>
              </div>
            </template>
          </el-table-column>
          <template #empty>
            <div class="empty">暂无人员,点上方「从飞书同步」拉取通讯录</div>
          </template>
        </el-table>
      </div>

      <div class="pager">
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

    <!-- 手动添加人员 -->
    <el-dialog v-model="addDialog" width="560px" top="12vh" destroy-on-close
      class="add-person-dialog" title="手动添加人员">
      <el-form :model="addForm" label-width="92px" class="add-person-form"
        label-position="left" size="large">
        <el-form-item label="花名" required>
          <!-- 花名实时查重:输入停 500ms 后查,状态显示在下方 -->
          <el-input v-model="addForm.name" placeholder="必填,展示用花名" clearable
            size="large" @input="onNameInput" @keyup.enter="submitAdd" />
          <div class="name-check" :class="`nc-${nameCheck.status}`">
            <template v-if="nameCheck.status === 'checking'">
              <el-icon class="nc-spin"><Loading /></el-icon> 正在检测花名是否可用…
            </template>
            <template v-else-if="nameCheck.status === 'ok'">
              <el-icon><CircleCheck /></el-icon> 花名可用
            </template>
            <template v-else-if="nameCheck.status === 'taken'">
              <el-icon><CircleClose /></el-icon> 该花名已存在,请换一个
            </template>
          </div>
        </el-form-item>
        <el-form-item label="真实姓名" required>
          <el-input v-model="addForm.real_name" placeholder="必填,加密存储" clearable
            size="large" @keyup.enter="submitAdd" />
        </el-form-item>
        <el-form-item label="手机">
          <el-input v-model="addForm.mobile" placeholder="选填" clearable
            size="large" />
        </el-form-item>
        <el-form-item label="邮箱">
          <el-input v-model="addForm.email" placeholder="选填" clearable
            size="large" @keyup.enter="submitAdd" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="large" @click="addDialog = false">取消</el-button>
        <el-button type="primary" size="large" :loading="adding"
          :disabled="nameCheck.status === 'taken'" @click="submitAdd">添加</el-button>
      </template>
    </el-dialog>

    <!-- 批量导入人员:下载模板 -> 上传解析预览 -> 勾选导入 -->
    <el-dialog v-model="importDialog" width="720px" top="8vh" destroy-on-close
      class="import-dialog" title="批量导入人员">
      <div class="import-head">
        <div class="import-tip">
          按模板填写四列:<b>花名</b>、<b>真实姓名</b>(必填)、手机、邮箱(选填)。
          上传后可勾选要导入的行,花名重复或已存在的无法勾选。
        </div>
        <div class="import-actions">
          <el-button :icon="Download" @click="handleDownloadTemplate">下载模板</el-button>
          <!-- http-request 覆盖默认上传,自己拿文件调预览接口;不自动上传到某地址 -->
          <el-upload :show-file-list="false" :http-request="handleImportFile"
            accept=".xlsx,.xls" :disabled="importParsing">
            <el-button type="primary" :icon="Upload" :loading="importParsing">
              {{ importFileName ? '重新选择' : '选择 Excel' }}
            </el-button>
          </el-upload>
          <span v-if="importFileName" class="import-fname">{{ importFileName }}</span>
        </div>
      </div>

      <div v-loading="importParsing" class="import-body">
        <el-table v-if="importRows.length" :data="importRows" max-height="420"
          @selection-change="(v) => (importPicked = v)"
          :row-key="(r) => r.row_no">
          <el-table-column type="selection" width="46" :selectable="importRowSelectable" />
          <el-table-column prop="row_no" label="行" width="52" align="center" />
          <el-table-column prop="name" label="花名" min-width="110" show-overflow-tooltip />
          <el-table-column prop="real_name" label="真实姓名" min-width="100"
            show-overflow-tooltip />
          <el-table-column prop="mobile" label="手机" width="130" show-overflow-tooltip />
          <el-table-column prop="email" label="邮箱" min-width="150" show-overflow-tooltip />
          <el-table-column label="状态" width="120">
            <template #default="{ row }">
              <el-tag size="small" :type="importStatusTag(row.status).type" effect="plain">
                {{ importStatusTag(row.status).text }}
              </el-tag>
            </template>
          </el-table-column>
        </el-table>
        <el-empty v-else :description="importParsing ? '解析中…' : '还没有数据,先下载模板填写并上传'" />
      </div>

      <template #footer>
        <span class="import-foot-tip" v-if="importRows.length">
          可导入 {{ importableRows.length }} 行,已勾选 {{ importPicked.length }} 行
        </span>
        <el-button @click="importDialog = false">取消</el-button>
        <el-button type="primary" :loading="importing"
          :disabled="!importPicked.length" @click="submitImport">
          导入勾选的 {{ importPicked.length }} 行
        </el-button>
      </template>
    </el-dialog>

    <!-- AI 总结结果:按字段分区展示 -->
    <el-dialog v-model="summaryDialog" width="720px" top="6vh" destroy-on-close
      :title="`AI 总结 - ${summaryPerson?.name || ''}`">
      <div v-loading="summaryLoading" class="summary-wrap">
        <!-- 固定字段(姓名/电话/邮箱等单值),有内容才展示 -->
        <template v-for="f in summaryData.fields" :key="f.key">
          <div v-if="summaryHas(f.key)" class="sum-item">
            <div class="sum-label">{{ f.label }}</div>
            <div class="sum-text">{{ summaryVal(f.key) }}</div>
          </div>
        </template>
        <!-- 其余内容:AI 按简历自身标题分出的段,标题+逐条内容 -->
        <div v-for="(sec, si) in summarySections" :key="'sec' + si" class="sum-item">
          <div class="sum-label">{{ sec.title }}</div>
          <ul class="sum-list">
            <li v-for="(x, i) in sec.items" :key="i">{{ x }}</li>
          </ul>
        </div>
        <div v-if="!summaryLoading && summaryData.summary_status === 'ok'
              && !summaryData.fields.some((f) => summaryHas(f.key))
              && summarySections.length === 0" class="summary-hint">
          未总结出有效信息，请检查 PDF 和 AI 配置后重新总结。
        </div>
      </div>
    </el-dialog>

    <!-- 找采集关联:给当前人员在采集库里找候选并确认绑定;查看则跳数据页定位 -->
    <MatchDialog v-model="matchDialog" mode="person"
      :person-id="matchPerson.id" :person-name="matchPerson.name"
      @view="handleViewCandidate" />

    <!-- 泄密校验结果:查看该人员所有绑定的校验记录。绑定→AI 查关键词→结果展示在这里 -->
    <el-dialog v-model="leakDialog" width="640px" top="8vh" destroy-on-close
      :title="`校验结果 - ${leakPerson.name || ''}`">
      <div v-loading="leakLoading">
        <el-empty v-if="!leakItems.length" description="该人员尚未绑定采集候选人,或绑定了但还未触发校验" />
        <template v-else>
          <div class="leak-item" v-for="(it, i) in leakItems" :key="i">
            <div class="leak-head">
              <span class="leak-head-left">
                <el-tag size="small" :type="it.verdict === 'leak' ? 'danger'
                  : it.verdict === 'suspect' ? 'warning' : 'info'"
                  effect="dark">
                  {{ it.verdict === 'leak' ? '泄露' : it.verdict === 'suspect' ? '存疑' : it.verdict === 'clean' ? '安全' : it.status === 'pending' ? '检查中' : '未开始' }}
                </el-tag>
                <span class="leak-geek">{{ it.cand_name || it.geek_id }}</span>
                <span class="leak-src">{{ it.source === 'detail' ? '详细' : it.source === 'brief' ? '简要' : '' }}</span>
              </span>
              <el-button link type="primary" size="small" @click="handleRecheck(it)"
                :loading="it.status === 'pending'">重新校验</el-button>
            </div>
            <div class="leak-body" v-if="it.status === 'ok' && it.verdict">
              <div class="leak-reason">{{ it.reason }}</div>
              <ul class="leak-hits" v-if="it.hits.length">
                <li v-for="(h, j) in it.hits" :key="j">{{ h }}</li>
              </ul>
            </div>
            <div class="leak-body" v-else-if="it.status === 'pending'">
              <span class="leak-pending-text">AI 正在校验中,稍后刷新看结果…</span>
            </div>
            <div class="leak-body leak-failed" v-else-if="it.status === 'failed'">
              <span>{{ it.reason || '校验出错,点重新校验重试' }}</span>
            </div>
          </div>
        </template>
      </div>
    </el-dialog>
  </div>
</template>

<style src="./page.css"></style>
<style scoped>
.data-page { display: flex; flex-direction: column; }
/* 表格内容不多,给卡片一个最大宽度靠左,避免超宽屏上被拉得稀疏 */
.data-page .table-card {
  max-width: 1200px;
  width: 100%;
}
.people-heading { display: flex; align-items: baseline; gap: var(--s-2); }
.data-page :deep(.table-wrap) {
  flex: none;
  min-height: 0;
  max-height: calc(100vh - 300px);
  overflow: auto;
}

.summary-hint { margin-top: 10px; font-size: 12px; color: var(--muted); }

/* AI 总结结果:字段分区卡片 */
.summary-wrap { max-height: 70vh; overflow: auto; min-height: 80px; }
.sum-item {
  display: flex; gap: 12px; padding: 10px 0;
  border-bottom: 1px dashed var(--line);
}
.sum-item:last-child { border-bottom: none; }
.sum-label {
  flex: none; width: 80px; font-weight: 600; font-size: 13px;
  color: var(--muted); padding-top: 1px;
}
.sum-text { flex: 1; min-width: 0; font-size: 13px; line-height: 1.7; white-space: pre-wrap; }
.sum-list { flex: 1; min-width: 0; margin: 0; padding-left: 18px; }
.sum-list li { font-size: 13px; line-height: 1.7; }
/* 未总结信息区:淡黄底强调,提醒这是没归到固定字段的内容 */
.sum-extra { background: #fffbe6; border-radius: 6px; padding: 10px 12px; margin-top: 4px; }
.sum-extra .sum-label { color: #b8860b; }

/* 手动添加人员弹窗:整体做大气,内边距充足 */
.add-person-dialog :deep(.el-dialog__header) {
  padding: 22px 26px 6px;
}
.add-person-dialog :deep(.el-dialog__title) {
  font-size: 18px; font-weight: 600;
}
.add-person-dialog :deep(.el-dialog__body) {
  padding: 16px 26px 4px;
}
.add-person-dialog :deep(.el-dialog__footer) {
  padding: 10px 26px 22px;
}
/* label 不换行(如"真实姓名"四字),字段行间距拉开 */
.add-person-form :deep(.el-form-item__label) {
  white-space: nowrap;
  font-size: 14px;
  color: #4b5563;
}
.add-person-form :deep(.el-form-item) {
  margin-bottom: 20px;
}
/* 花名实时查重状态行:小字 + 图标,占位不跳动 */
.name-check {
  display: flex; align-items: center; gap: 5px;
  font-size: 12px; line-height: 1.6; min-height: 20px; margin-top: 3px;
}
.name-check.nc-checking { color: #909399; }
.name-check.nc-ok { color: #1f9254; }
.name-check.nc-taken { color: #d64545; }
.name-check .nc-spin { animation: nc-rotate 0.9s linear infinite; }
@keyframes nc-rotate { to { transform: rotate(360deg); } }

/* 批量导入弹窗 */
.import-head { margin-bottom: 14px; }
.import-tip {
  font-size: 13px; color: #606266; line-height: 1.7; margin-bottom: 12px;
  padding: 10px 12px; background: #f7f8fa; border-radius: 8px;
}
.import-tip b { color: #303133; }
.import-actions { display: flex; align-items: center; gap: 10px; }
.import-fname { font-size: 12px; color: #909399; }
.import-body { min-height: 120px; }
.import-foot-tip { font-size: 12px; color: #909399; margin-right: auto; }
.import-dialog :deep(.el-dialog__footer) { display: flex; align-items: center; gap: 10px; }

/* 操作列图标按钮:横向排列、居中、留间距 */
.no-realname { color: #c0c4cc; font-size: 12px; }
.op-icons { display: flex; justify-content: center; align-items: center; gap: 8px; }
/* Element Plus 默认给相邻 button 加 margin-left:12px,而上传按钮包在 el-upload 里
   不算相邻 button,导致第一个间隙 8px、后面 20px 忽宽忽窄。这里清掉自带 margin,
   间距统一交给上面的 gap;同时把 el-upload 也当 flex 项对齐,消掉它的行高偏移。 */
.op-icons :deep(.el-button) { margin: 0; }
/* 识别质量"待核"标记:另起一行显示在状态标签下方 */
.flag-tag { display: block; margin-top: 4px; cursor: help; }

/* 顶部工具栏:筛选组与动作组两端对齐,窄屏自动换行 */
.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 16px;
  margin-bottom: 14px;
}
/* 筛选表单内的 form-item 去掉底部外边距,和动作组同一基线 */
.toolbar-filter { display: flex; flex-wrap: wrap; align-items: center; }
.toolbar-filter :deep(.el-form-item) { margin-bottom: 0; }
.people-search { width: 200px; }
.search-action { width: 24px; height: 24px; padding: 0; }
.more-arrow { margin-left: var(--s-2); }
.toolbar-actions { display: flex; align-items: center; gap: var(--s-2); flex-wrap: wrap; }
.toolbar-actions :deep(.el-button + .el-button) { margin-left: 0; }

/* 批量操作条:整体一个浅底圆角条,左动作右终止,两端对齐。
   固定高 + 定宽,计数/按钮出现消失都不抖动。 */
.batch-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 14px;
  padding: 10px 14px;
  min-height: 52px;
  box-sizing: border-box;
  background: var(--c-bg-panel);
  border: 0;
  border-radius: var(--r-md);
  transition: background var(--dur-base);
}
/* 有选中时整条高亮一点,给出"已进入批量态"的反馈 */
.batch-bar.has-sel {
  background: var(--c-accent-wash);
}
.batch-left { display: flex; align-items: center; gap: var(--s-2); flex-wrap: wrap; }
.batch-right { display: flex; align-items: center; gap: var(--s-2); flex-wrap: wrap; }
.batch-left :deep(.el-button + .el-button), .batch-right :deep(.el-button + .el-button) { margin-left: 0; }
/* 已选信息区:计数文字变化在内部,不推挤按钮 */
.sel-info {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--el-text-color-regular);
  margin-left: 4px;
}
.sel-info b { color: var(--el-color-primary); font-weight: 600; }
.sel-all-btn { padding: 0; height: auto; }
.op-icons :deep(.el-upload) { display: inline-flex; line-height: 0; }
/* 下拉里的"删除"项标红,和其它操作区分开 */
:deep(.el-dropdown-menu__item.danger-item) { color: var(--el-color-danger); }
/* 禁用人员:花名置灰 + 小标签 */
.name-disabled { color: #b0b3b8; text-decoration: line-through; }
.disabled-tag { margin-left: 6px; }

/* 泄密校验结果弹窗:每个绑定一条卡片 */
.leak-item {
  border: 1px solid var(--line); border-radius: 8px; padding: 12px 14px; margin-bottom: 10px;
}
.leak-head {
  display: flex; align-items: center; justify-content: space-between; gap: 10px;
}
.leak-head-left { display: flex; align-items: center; gap: 8px; }
.leak-geek { font-size: 13px; font-weight: 500; color: #303133; }
.leak-src { font-size: 11px; color: #a8abb2; }
.leak-body { margin-top: 8px; }
.leak-reason { font-size: 13px; color: #4b5563; margin-bottom: 6px; line-height: 1.6; }
.leak-hits { margin: 0; padding-left: 18px; }
.leak-hits li { font-size: 12px; color: #d64545; line-height: 1.6; }
.leak-pending-text { font-size: 12px; color: #a8abb2; }
.leak-failed { font-size: 12px; color: #a8abb2; }
</style>
