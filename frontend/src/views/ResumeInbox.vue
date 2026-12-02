<script setup>
// 简历匹配 - 暂存区:批量上传 PDF,系统按文件名抠姓名匹配人员,人工逐条确认绑定
import { ref, computed, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { UploadFilled, View, Delete, Link, Refresh, MagicStick } from '@element-plus/icons-vue'
import {
  uploadInbox, getInbox, bindInbox, bindUniqueInbox, deleteInbox, fetchInboxBlob,
  cleanupMissingInbox, clearDuplicateInbox, rematchInbox, getPersons,
} from '../api'

const list = ref([])         // 暂存记录列表
const total = ref(0)
// 分页(客户端):列表一次性取回,前端切页。梯度与人员页一致,默认 10。
const page = ref(1)
const pageSize = ref(10)
const pagedList = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return list.value.slice(start, start + pageSize.value)
})
// 远程搜人:每行绑定下拉支持搜全库。key=inbox id → 该行的搜索结果选项列表
const searchOpts = ref({})     // { [inboxId]: [{person_id,name,real_name,has_resume}] }
const searching = ref({})      // { [inboxId]: bool } 该行远程搜索请求中
const loading = ref(false)
const uploading = ref(false)
const uploadTotal = ref(0)    // 本次批量上传总文件数
const uploadDone = ref(0)     // 已完成(含成功/失败)文件数,用于进度展示
const bindingId = ref(0)     // 正在绑定的暂存记录 id
// 每条记录当前选中的目标人员 id(候选下拉/单选用),key 是 inbox id
const pickPerson = ref({})

async function loadList() {
  loading.value = true
  try {
    const data = await getInbox(true)   // 只看未绑定
    list.value = data.items
    total.value = data.total
    // 唯一匹配的默认预选那个候选人,省得再点
    const pick = {}
    for (const it of list.value) {
      if (it.match_status === 'one' && it.candidates.length) {
        pick[it.id] = it.candidates[0].person_id
      }
    }
    pickPerson.value = pick
    // 列表变短时,把页码收敛到有效范围,免得停在空页
    const maxPage = Math.max(1, Math.ceil(list.value.length / pageSize.value))
    if (page.value > maxPage) page.value = maxPage
  } catch (e) {
    // 拦截器已提示
  } finally {
    loading.value = false
  }
}

// 远程搜人:某行绑定框输入关键词,搜全库人员(花名/真名/手机),结果塞进该行下拉。
// 空关键词不搜(el-select 会带回默认候选)。搜到的人合并进 searchOpts,供该行选择绑定。
async function remoteSearchPerson(inboxId, kw) {
  const q = (kw || '').trim()
  if (!q) { searchOpts.value[inboxId] = []; return }
  searching.value[inboxId] = true
  try {
    const data = await getPersons({ q, page: 1, size: 20 })
    searchOpts.value[inboxId] = (data.items || []).map((p) => ({
      person_id: p.id,
      name: p.name || '',
      real_name: p.real_name || '',
      has_resume: !!p.resume_file,
    }))
  } catch (e) {
    searchOpts.value[inboxId] = []
  } finally {
    searching.value[inboxId] = false
  }
}

// 某行下拉最终可选项 = 系统匹配的候选 + 远程搜到的人(按 person_id 去重)
function rowOptions(row) {
  const merged = [...(row.candidates || [])]
  const seen = new Set(merged.map((c) => c.person_id))
  for (const o of (searchOpts.value[row.id] || [])) {
    if (!seen.has(o.person_id)) { merged.push(o); seen.add(o.person_id) }
  }
  return merged
}

// 当前列表里"唯一匹配"的条数,用来在一键按钮上显示数量、无则禁用
const uniqueCount = computed(
  () => list.value.filter((it) => it.match_status === 'one').length,
)
const bindingUnique = ref(false)
const cleaning = ref(false)   // 清理失效记录请求中
const clearingDup = ref(false)   // 清理重复(候选都已有简历)请求中
const rematching = ref(false)   // 重新匹配请求中

// 重新匹配:更新人员后老匹配结果会过期,拿最新人员库对未绑定记录重跑一遍
async function handleRematch() {
  rematching.value = true
  try {
    const res = await rematchInbox()
    ElMessage.success(res.message || '已重新匹配')
    await loadList()
  } catch (e) {
    // 拦截器已提示
  } finally {
    rematching.value = false
  }
}

// "候选人全都已有简历"的条数:这类是之前已绑过、重复传上来的多余件,可一键删
const dupCount = computed(
  () => list.value.filter(
    (it) => it.candidates.length && it.candidates.every((c) => c.has_resume),
  ).length,
)

// 批量删除"候选人已有简历"的重复暂存记录(之前已绑过的重复件),未绑定的正常件不动
async function handleClearDuplicates() {
  try {
    await ElMessageBox.confirm(
      `将删除 ${dupCount.value} 条重复记录:这些简历的候选人当前都已有简历,`
      + '说明是之前已绑过、这次重复传上来的多余件,删掉不影响已绑定的人。'
      + '候选人还没简历的、没匹配到人的都不会动。确定删除?',
      '清理重复记录', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch { return }
  clearingDup.value = true
  try {
    const res = await clearDuplicateInbox()
    ElMessage.success(res.message || '已清理')
    await loadList()
  } catch (e) {
    // 拦截器已提示
  } finally {
    clearingDup.value = false
  }
}

// 清理"文件已丢失"的未绑定死记录(打开预览全 404 的那批)
async function handleCleanupMissing() {
  try {
    await ElMessageBox.confirm(
      '将清理那些"文件已丢失"的暂存记录:磁盘上 PDF 已不存在(打开预览会 404)的记录会被删除。'
      + '这些文件找不回了,清理后重新上传即可。已绑定的不受影响。确定清理?',
      '清理失效记录', { type: 'warning' },
    )
  } catch { return }
  cleaning.value = true
  try {
    const res = await cleanupMissingInbox()
    ElMessage.success(res.message || '已清理')
    await loadList()
  } catch (e) {
    // 拦截器已提示
  } finally {
    cleaning.value = false
  }
}

// 一键绑定所有唯一匹配(后端只绑目标无旧简历的,会覆盖的跳过留人工确认)
async function handleBindUnique() {
  try {
    await ElMessageBox.confirm(
      `将自动绑定 ${uniqueCount.value} 份唯一匹配的简历(目标已有旧简历的会跳过,留你手动确认)。继续?`,
      '一键绑定唯一匹配', { type: 'info', confirmButtonText: '开始绑定', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  bindingUnique.value = true
  try {
    const res = await bindUniqueInbox()
    if (res.success) ElMessage.success(res.message)
    else ElMessage.warning(res.message)
    await loadList()
  } catch (e) {
    // 拦截器已提示
  } finally {
    bindingUnique.value = false
  }
}

// el-upload 自定义上传:收集文件后统一走批量接口。这里逐个触发,累积到一次请求。
// 为简单起见:每次选文件就整批传(el-upload 会对多选逐个调 http-request)。
const pendingFiles = ref([])
let flushTimer = null
function onUploadRequest(option) {
  pendingFiles.value.push(option.file)
  // 多选时 el-upload 连续触发多次,用微延时合并成一次批量上传
  if (flushTimer) clearTimeout(flushTimer)
  flushTimer = setTimeout(flushUpload, 300)
}

// 每批最多传几个:一次全传易超 nginx 请求体上限(413),按批拆开每批都在限额内。
const BATCH_SIZE = 10

async function flushUpload() {
  const files = pendingFiles.value.slice()
  pendingFiles.value = []
  if (!files.length) return
  uploading.value = true
  // 进度:总数 + 已完成,给用户看批量进展
  uploadTotal.value = files.length
  uploadDone.value = 0
  let okCount = 0
  let failCount = 0
  try {
    // 按 BATCH_SIZE 拆批,逐批串行上传(不并发:一次一批,慢而稳,也不会一次性顶爆上限)
    for (let i = 0; i < files.length; i += BATCH_SIZE) {
      const batch = files.slice(i, i + BATCH_SIZE)
      const fd = new FormData()
      for (const f of batch) fd.append('files', f)
      try {
        const res = await uploadInbox(fd)
        if (res.success) okCount += batch.length
        else failCount += batch.length
      } catch (e) {
        failCount += batch.length   // 单批失败不中断,继续传后面的批次
      }
      uploadDone.value += batch.length
      // 每批传完就刷新列表,用户能实时看到已入库的简历
      await loadList()
    }
    if (failCount === 0) {
      ElMessage.success(`上传完成,共 ${okCount} 份`)
    } else {
      ElMessage.warning(`上传完成:成功 ${okCount} 份,失败 ${failCount} 份`)
    }
  } finally {
    uploading.value = false
    uploadTotal.value = 0
    uploadDone.value = 0
  }
}

function beforeUpload(file) {
  const ok = file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf')
  if (!ok) ElMessage.error(`${file.name} 不是 PDF,已跳过`)
  return ok
}

// 确认绑定:把某条暂存简历绑到选中的人员
async function handleBind(item) {
  const pid = pickPerson.value[item.id]
  if (!pid) {
    ElMessage.warning('请先选择要绑定的人员')
    return
  }
  // 从"候选 + 远程搜到的人"里找目标(手动搜出来的不在 candidates 里,要一起查)
  const target = rowOptions(item).find((c) => c.person_id === pid)
  // 目标已有简历时二次确认(会覆盖旧简历)
  if (target && target.has_resume) {
    try {
      await ElMessageBox.confirm(
        `「${target.name}」已有简历,绑定将设为新简历(旧的被替换)。继续?`,
        '确认绑定', { type: 'warning', confirmButtonText: '继续绑定', cancelButtonText: '取消' },
      )
    } catch {
      return
    }
  }
  bindingId.value = item.id
  try {
    const res = await bindInbox(item.id, pid)
    if (res.success) {
      ElMessage.success(res.message)
      await loadList()
    } else {
      ElMessage.error(res.message)
    }
  } catch (e) {
    // 拦截器已提示
  } finally {
    bindingId.value = 0
  }
}

// 删除暂存记录
async function handleDelete(item) {
  try {
    await ElMessageBox.confirm(
      `删除暂存简历「${item.orig_filename}」?文件将一并移除。`,
      '删除确认', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await deleteInbox(item.id)
    ElMessage.success('已删除')
    await loadList()
  } catch (e) {
    // 拦截器已提示
  }
}

// 预览暂存 PDF:拉 blob 本地开窗
async function handlePreview(item) {
  try {
    const blob = await fetchInboxBlob(item.id)
    const url = URL.createObjectURL(blob)
    window.open(url, '_blank')
    setTimeout(() => URL.revokeObjectURL(url), 60000)
  } catch (e) {
    // 拦截器已提示
  }
}

// 匹配状态的展示文案与色
function statusText(s) {
  if (s === 'one') return '唯一匹配'
  if (s === 'many') return '多个候选'
  return '未匹配'
}
function statusType(s) {
  if (s === 'one') return 'success'
  if (s === 'many') return 'warning'
  return 'info'
}

onMounted(() => loadList())
</script>

<template>
  <div class="content-inner data-page">
    <section class="card table-card">
      <div class="card-head">
        <span class="card-title">简历匹配</span>
        <span class="count-badge">{{ total }} 待处理</span>
      </div>

      <div class="tip page-tip">
        批量上传 PDF 简历,系统按文件名里的姓名自动匹配简历库人员。
        唯一匹配的已预选好,点「绑定」即可;多候选或没匹配到的,手动选人再绑定。
        绑定后到「人员」页点击 AI 总结。
      </div>

      <!-- 上传拖拽区:支持多选批量 -->
      <el-upload
        drag multiple :show-file-list="false"
        :before-upload="beforeUpload"
        :http-request="onUploadRequest"
        accept="application/pdf"
        class="inbox-upload"
      >
        <el-icon class="upload-icon"><UploadFilled /></el-icon>
        <div class="upload-text">
          把 PDF 简历拖到这里,或<em>点击选择</em>(可多选)
        </div>
        <template #tip>
          <div class="upload-tip">文件名最好含姓名,如「张三.pdf」「张三-Java-3年.pdf」,匹配更准</div>
        </template>
      </el-upload>

      <div class="toolbar">
        <el-button :icon="Refresh" :loading="loading" @click="loadList">刷新</el-button>
        <!-- 重新匹配:更新完人员(补真名/新同步的人)后点这个,之前"未匹配"的能重新对上 -->
        <el-button :icon="Refresh" :loading="rematching" @click="handleRematch">
          重新匹配
        </el-button>
        <el-button type="primary" :icon="MagicStick"
          :loading="bindingUnique" :disabled="!uniqueCount"
          @click="handleBindUnique">
          一键绑定唯一匹配<template v-if="uniqueCount"> ({{ uniqueCount }})</template>
        </el-button>
        <!-- 批量删"候选人都已有简历"的重复件(之前已绑过、重复传上来的多余件) -->
        <el-button type="danger" plain :icon="Delete"
          :loading="clearingDup" :disabled="!dupCount"
          @click="handleClearDuplicates">
          清理重复<template v-if="dupCount"> ({{ dupCount }})</template>
        </el-button>
        <!-- 清理文件已丢失的死记录(打开全 404 的那批);挂卷前上传随容器重建丢失的历史遗留 -->
        <el-button :loading="cleaning" @click="handleCleanupMissing">
          清理失效记录
        </el-button>
        <span v-if="uploading" class="uploading-hint">
          上传中 {{ uploadDone }}/{{ uploadTotal }} ...
        </span>
      </div>

      <div class="table-wrap" v-loading="loading">
        <el-table :data="pagedList" stripe style="width: 100%" row-key="id">
          <el-table-column label="文件名" min-width="320" show-overflow-tooltip>
            <template #default="{ row }">{{ row.orig_filename }}</template>
          </el-table-column>
          <el-table-column label="匹配" width="100" align="center">
            <template #default="{ row }">
              <el-tag :type="statusType(row.match_status)" size="small">
                {{ statusText(row.match_status) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="绑定到" min-width="280">
            <template #default="{ row }">
              <!-- 可搜索下拉:默认列出系统匹配的候选,输入姓名/手机远程搜全库自己选人。
                   filterable + remote:输入触发 remoteSearchPerson,结果并进选项。 -->
              <el-select v-model="pickPerson[row.id]"
                placeholder="选择/搜索人员(姓名·手机)" size="small" style="width: 100%"
                filterable remote :remote-method="(kw) => remoteSearchPerson(row.id, kw)"
                :loading="!!searching[row.id]" clearable>
                <el-option v-for="c in rowOptions(row)" :key="c.person_id"
                  :value="c.person_id"
                  :label="`${c.name}${c.real_name ? ' / ' + c.real_name : ''}${c.has_resume ? ' (已有简历)' : ''}`" />
              </el-select>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="210" align="center" fixed="right">
            <template #default="{ row }">
              <el-button size="small" :icon="View" @click="handlePreview(row)">预览</el-button>
              <!-- 解除禁用:选了人就能绑(含手动搜出来的);没选点了会提示 -->
              <el-button size="small" type="primary" :icon="Link"
                :loading="bindingId === row.id"
                @click="handleBind(row)">绑定</el-button>
              <el-button size="small" type="danger" :icon="Delete" circle
                @click="handleDelete(row)" />
            </template>
          </el-table-column>
          <template #empty>
            <div class="empty">暂无待处理简历,上传 PDF 开始匹配</div>
          </template>
        </el-table>
      </div>

      <!-- 分页:客户端切页,梯度与人员页一致,默认 10 -->
      <div class="pager" v-if="list.length">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :page-sizes="[10, 20, 50, 100]"
          :total="list.length"
          layout="total, sizes, prev, pager, next, jumper"
          background />
      </div>
    </section>
  </div>
</template>

<style src="./page.css"></style>
<style scoped>
.data-page { display: flex; flex-direction: column; }
.data-page .table-card { max-width: 1200px; width: 100%; }
.page-tip { margin: 4px 0 16px; }
.data-page :deep(.table-wrap) { flex: none; min-height: 0; max-height: calc(100vh - 330px); overflow: auto; }

/* 上传拖拽区样式 */
.inbox-upload { margin-bottom: 16px; }
.inbox-upload :deep(.el-upload-dragger) { padding: 28px 0; }
.upload-icon { font-size: 42px; color: var(--el-color-primary); margin-bottom: 8px; }
.upload-text { color: #606266; }
.upload-text em { color: var(--el-color-primary); font-style: normal; }
.upload-tip { color: #909399; font-size: 12px; margin-top: 6px; }

.toolbar { display: flex; align-items: center; gap: 12px; margin-bottom: 8px; }
.uploading-hint { color: var(--el-color-primary); font-size: 13px; }
.muted { color: #c0c4cc; font-size: 13px; }
.empty { color: #909399; padding: 20px 0; text-align: center; }
.pager { display: flex; justify-content: flex-end; margin-top: 12px; }
</style>
