<script setup>
import { computed, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Back, Refresh } from '@element-plus/icons-vue'
import OpinionJudgement from '../components/OpinionJudgement.vue'
import OpinionAnalysisDetail from '../components/OpinionAnalysisDetail.vue'
import { useOpinionAnalysis } from '../composables/useOpinionAnalysis'
import OpinionBackfillDialog from '../components/OpinionBackfillDialog.vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '../api'
import { usePolling } from '../composables/usePolling'
import MediaSearchOptions from '../components/MediaSearchOptions.vue'
import { createMediaLoader } from '../api/mediaLoader'
import { useLatestRequest } from '../composables/useLatestRequest'
import { returnToCollection } from '../desktop'
import PlatformLogo from '../components/PlatformLogo.vue'
import PlatformSessionStatus from '../components/PlatformSessionStatus.vue'
import SavedPostImages from '../components/SavedPostImages.vue'
import CollectionKeywordFilter from '../components/CollectionKeywordFilter.vue'
import RecognitionFilter from '../components/RecognitionFilter.vue'
import { collectionOptions, defaultMediaOptions } from '../mediaOptions'

const route = useRoute()
const router = useRouter()
const platform = computed(() => route.path.split('/').at(-1))
const labels = { douyin: '抖音', weibo: '微博', toutiao: '今日头条', baidu: '百度搜索' }
const defaults = () => defaultMediaOptions(platform.value)
const keyword = ref(''), options = ref(defaults()), tab = ref('posts'), advanced = ref(false)
const source = ref({}), posts = shallowRef([]), tasks = shallowRef([]), plans = shallowRef([])
const related = shallowRef([]), relatedTotal = ref(0), relatedPage = ref(1)
const total = ref(0), taskTotal = ref(0), page = ref(1), taskPage = ref(1), taskFilter = ref(null)
const qInput = ref(''), query = ref('')
const collectionKeyword = ref('')
const recognition = ref('all')
const loaded = ref(false), error = ref(''), busy = ref(false)
const planOpen = ref(false), planSaving = ref(false), planId = ref(null), plan = ref({})
const detailOpen = ref(false), detail = shallowRef(null)
const savingTask = ref(null)
const workspaceRoot = ref(null)
const loader = createMediaLoader(api)
const detailRequest = useLatestRequest()
let epoch = 0
const disabled = computed(() => busy.value || !loaded.value || source.value.available === false || !!source.value.blocked ||
  source.value.safety?.hour_remaining === 0 || source.value.safety?.day_remaining === 0)
const statusLabels = { pending: '排队中', running: '采集中', done: '已结束', paused: '已暂停', risk: '需检查平台登录或验证', failed: '异常停止' }
const reasons = { target_reached: '达到本轮目标条数', bounded_limit: '达到滚动或翻页上限',
  page_limit_reached: '已完成设定页数',
  empty_search: '平台未返回相关结果', no_more_results: '连续滚动未发现新结果', last_page: '已到最后一页',
    watermark_reached: '已到历史采集位置', user_pause: '手动暂停', platform_attention_required: '需要检查平台页',
    visible_snapshot_saved: '已保存当前页，未继续翻页', hourly_budget: '本小时访问预算已用完',
    daily_budget: '近24小时访问预算已用完', page_or_control_error: '页面或控制异常，已停止', platform_paused: '平台已暂停' }
const contentScopes = { full_post: '响应中的完整长文', post_text: '帖子正文',
  search_excerpt: '搜索摘要（长文未展开）', search_snippet: '搜索页标题与摘要', search_card: '搜索卡片文案（不含视频口播）' }
const date = value => value ? new Date(typeof value === 'number' ? value * 1000 : value).toLocaleString('zh-CN', { hour12: false }) : '—'
const safetyMessage = computed(() => {
  const safety = source.value.safety
  if (!safety) return ''
  const limits = `自动操作间隔至少 ${safety.action_interval} 秒；近一小时剩余 ${safety.hour_remaining} 次，近24小时剩余 ${safety.day_remaining} 次`
  return safety.next_task_at * 1000 > Date.now() ? `${limits}；任务冷却至 ${date(safety.next_task_at)}` : limits
})
const params = () => ({ platform: platform.value, task_id: taskFilter.value || undefined, q: query.value,
  ...(collectionKeyword.value?{keyword:collectionKeyword.value}:{}),
  ...(recognition.value !== 'all' ? { recognition: recognition.value } : {}),
  include_duplicates: false })
const opinion = useOpinionAnalysis(api, params)
const { state: opinionState, selectionKey } = opinion
const postTable = ref(null)
const selection = opinion.bindSelection(postTable, () => posts.value, () => tab.value === 'posts')
const fillAnalyses = () => opinion.openBackfill()

function clearView(view) {
  if (view === 'posts') { posts.value = []; total.value = 0 }
  else if (view === 'tasks') { tasks.value = []; taskTotal.value = 0 }
  else if (view === 'related-searches') { related.value = []; relatedTotal.value = 0 }
  else plans.value = []
}
async function load(config = {}) {
  const stamp = epoch
  const key = platform.value
  const view = tab.value
  try {
    const queryParams = view === 'related-searches' ? {task_id:taskFilter.value || undefined,q:query.value,page:relatedPage.value,page_size:10,...(collectionKeyword.value?{keyword:collectionKeyword.value}:{})}
      : view === 'posts' ? { ...params(), page: page.value, page_size: 10 }
      : view === 'tasks' ? { page: taskPage.value, page_size: 10 } : {}
    const result = await loader.load(key, view, queryParams, config)
    if (stamp !== epoch || config.signal?.aborted) return
    source.value = result.source
    if (view === 'posts') {
      posts.value = result.data.items; total.value = result.data.total
      page.value = result.data.page || page.value
    } else if(view==='related-searches') {
      related.value=result.data.items;relatedTotal.value=result.data.total;relatedPage.value=result.data.page || relatedPage.value
    } else if (view === 'tasks') {
      tasks.value = result.data.items; taskTotal.value = result.data.total
      taskPage.value = result.data.page || taskPage.value
    }
    else plans.value = result.data.items
    loaded.value = true; error.value = ''
  } catch (failure) {
    if (stamp === epoch && !config.signal?.aborted) {
      clearView(view); loaded.value = false
      error.value = '无法读取本地任务服务，请刷新后重试'
    }
    throw failure
  }
}
const { refresh } = usePolling(load, 0)
function reload() { loader.invalidate(); return refresh({ cancel: true }) }
watch(platform, () => {
  epoch++; loaded.value = false; source.value = {}; posts.value = []; tasks.value = []; plans.value = []
  total.value = 0; taskTotal.value = 0; page.value = 1; taskPage.value = 1
  related.value=[];relatedTotal.value=0;relatedPage.value=1;tab.value='posts'
  keyword.value = ''; options.value = defaults(); taskFilter.value = null
  query.value = ''; qInput.value = ''; collectionKeyword.value=''; recognition.value='all'
  detailOpen.value = false; detail.value = null; planOpen.value = false; error.value = ''; void reload()
  void detailRequest(async () => null, () => {})
})
watch([page, taskPage, relatedPage, taskFilter, query, tab], () => { epoch++; void refresh({ cancel: true }) })
function filter() { page.value = 1;relatedPage.value=1; query.value = qInput.value.trim(); void reload() }
function filterKeyword() {
  page.value=1;relatedPage.value=1;epoch++
  workspaceRoot.value?.closest('main')?.scrollTo({top:0,left:0,behavior:'instant'})
  void reload()
}
function filterTask(id) { page.value = 1; taskFilter.value = id; tab.value = 'posts' }
function relatedTask(id) { relatedPage.value=1;taskFilter.value=id;tab.value='related-searches' }
async function act(operation) {
  if (busy.value) return
  busy.value = true
  try { await operation(); await reload() } catch { /* API displays the error. */ }
  finally { busy.value = false }
}
function submit() {
  const word = keyword.value.trim()
  if (!word) { ElMessage.warning('请输入关键词'); return }
  return act(async () => {
    await api.post('/desktop/media/tasks', { platform: platform.value, keyword: word, options: collectionOptions(platform.value, options.value) })
    tab.value = 'tasks'; ElMessage.success('任务已加入队列')
  })
}
function searchOnly() {
  const word = keyword.value.trim()
  if (!word) { ElMessage.warning('请输入关键词'); return }
  return act(() => api.post(`/desktop/media/sources/${platform.value}/search`, { keyword: word }, { timeout: 95000 }))
}
const openSource = () => act(() => api.post(`/desktop/media/sources/${platform.value}/open`))
const unblock = () => act(() => api.post(`/desktop/media/sources/${platform.value}/unblock`))
const pause = task => act(() => api.post(`/desktop/media/tasks/${task.id}/pause`))
const rerun = task => act(() => api.post(`/desktop/media/tasks/${task.id}/rerun`))
const runPlan = item => act(async () => {
  await api.post('/desktop/media/tasks', { platform: item.platform, keyword: item.keyword, options: collectionOptions(item.platform,item.options), plan_id: item.id })
  tab.value = 'tasks'
})
function editPlan(item = null) {
  planId.value = item?.id || null
  plan.value = { platform: platform.value, keyword: item?.keyword || keyword.value.trim(),
    enabled: !!item?.enabled, interval_minutes: item?.interval_minutes || 1440,
    options: collectionOptions(platform.value, JSON.parse(JSON.stringify(item?.options || options.value))) }
  planOpen.value = true
}
async function savePlan() {
  if (!plan.value.keyword.trim()) { ElMessage.warning('请输入关键词'); return }
  if (planSaving.value) return
  planSaving.value = true
  const sourceKey = platform.value
  try {
    const path = '/desktop/media/plans' + (planId.value ? `/${planId.value}` : '')
    await api[planId.value ? 'put' : 'post'](path, plan.value)
    if (sourceKey === platform.value) { planOpen.value = false; await reload() }
  } catch { /* API displays the error. */ }
  finally { planSaving.value = false }
}
async function removePlan(item) {
  try { await ElMessageBox.confirm(`删除“${item.keyword}”计划？已采集的数据会保留。`, '删除计划', { type: 'warning' }) }
  catch { return }
  await act(() => api.delete(`/desktop/media/plans/${item.id}`))
}
async function showDetail(item) {
  const key = platform.value
  try {
    await detailRequest(options => api.get(`/desktop/media/posts/${item.id}`, {
      ...options,params:platform.value==='baidu' && taskFilter.value?{task_id:taskFilter.value}:undefined }), result => {
      if (key === platform.value) { detail.value = result; detailOpen.value = true }
    })
  } catch { /* API displays the error. */ }
}
const openOriginal = () => act(() => api.post(`/desktop/media/posts/${detail.value.id}/open`))
async function saveTaskResults(task) {
  if(savingTask.value!==null)return
  savingTask.value=task.id
  try {
    const blob=await api.get(`/desktop/media/tasks/${task.id}/results/export`,{responseType:'blob'})
    const url=URL.createObjectURL(blob),anchor=document.createElement('a')
    anchor.href=url;anchor.download=`百度-任务${task.id}-结果.zip`;anchor.click()
    setTimeout(()=>URL.revokeObjectURL(url),1000)
    await reload()
  } catch { /* API displays the error. */ }
  finally { savingTask.value=null }
}
</script>

<template>
  <div ref="workspaceRoot" class="content-inner media-workspace">
    <section class="media-controls" aria-label="采集操作">
    <div class="media-toolbar media-heading">
      <el-button text :icon="Back" @click="returnToCollection(router)">返回采集</el-button>
      <button class="platform-page-trigger" :title="'打开' + labels[platform] + ' / 登录'" :aria-label="'打开' + labels[platform] + ' / 登录'" :disabled="busy" @click="openSource"><PlatformLogo :platform="platform" /></button>
      <span class="heading-spacer"></span>
      <PlatformSessionStatus :login="source.login" :requires-login="platform !== 'baidu'" />
      <el-button v-if="!['posts','related-searches'].includes(tab)" :disabled="busy" :icon="Refresh" circle title="刷新任务与结果" aria-label="刷新任务与结果" @click="reload" />
    </div>
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <el-alert v-if="source.available === false" title="本地采集功能未就绪，请重启软件后重试" type="error" :closable="false" />
    <el-alert v-if="source.blocked" :title="source.message || '该平台已暂停'" type="warning" :closable="false">
      <el-button :disabled="busy" @click="unblock">已处理，解除暂停</el-button>
    </el-alert>
    <el-alert v-if="!source.blocked && safetyMessage" :title="safetyMessage" type="info" :closable="false" />
    <el-form inline @submit.prevent="submit" class="media-search">
      <el-form-item label="关键词"><el-input v-model="keyword" maxlength="100" clearable /></el-form-item>
      <el-form-item v-if="['douyin','toutiao'].includes(platform)"><el-button :disabled="disabled" @click="searchOnly">只搜索</el-button></el-form-item>
      <el-form-item><el-button type="primary" native-type="submit" :disabled="disabled" :loading="busy">开始采集</el-button></el-form-item>
      <el-form-item><el-button :disabled="!loaded || busy" @click="editPlan()">保存为计划</el-button></el-form-item>
      <el-form-item><el-button @click="advanced = !advanced">{{ advanced ? '收起选项' : '采集选项' }}</el-button></el-form-item>
    </el-form>
    <el-form v-if="advanced" label-position="top"><MediaSearchOptions :platform="platform" :options="options" /></el-form>
    </section>
    <el-tabs v-model="tab" class="media-results">
      <el-tab-pane name="posts" label="采集结果">
        <div class="media-toolbar">
          <CollectionKeywordFilter v-model="collectionKeyword" :platform="platform" @change="filterKeyword" />
          <RecognitionFilter v-model="recognition" @change="filterKeyword" />
          <el-input v-model="qInput" placeholder="搜索内容或作者" clearable class="media-query" @keyup.enter="filter" @clear="filter" />
          <el-button @click="filter">搜索</el-button>

          <el-tag v-if="taskFilter" closable @close="filterTask(null)">任务 #{{ taskFilter }}</el-tag>
          <el-button :loading="opinionState.busy" @click="fillAnalyses">补齐判定<template v-if="opinionState.selectedIds.length">（{{ opinionState.selectedIds.length }}）</template></el-button>
          <el-button :icon="Refresh" :disabled="busy" class="result-refresh" @click="reload">刷新</el-button>
        </div>
        <el-table :key="selectionKey" ref="postTable" :data="posts" row-key="id" empty-text="暂无采集结果" @row-dblclick="showDetail" @select="selection.onSelect" @select-all="selection.onSelect">
          <el-table-column type="selection" width="44" :selectable="opinion.canSelect" />
          <el-table-column label="内容" min-width="320"><template #default="{ row }"><el-button link type="primary" class="media-excerpt" @click="showDetail(row)">{{ row.title || row.content }}</el-button><SavedPostImages v-if="row.media?.length" compact :post-id="row.id" :task-id="taskFilter" :media="row.media" /></template></el-table-column>
          <el-table-column prop="author" :label="platform === 'baidu' ? '来源' : '作者'" width="120" show-overflow-tooltip />
          <el-table-column label="AI判定" width="120"><template #default="{ row }"><OpinionJudgement :analysis="row.ai_analysis" @open="showDetail(row)" /></template></el-table-column>
          <el-table-column v-if="platform !== 'baidu'" label="发布时间" width="140"><template #default="{ row }">{{ date(row.published_at) }}</template></el-table-column>
          <el-table-column label="相似内容" width="100"><template #default="{ row }">{{ row.duplicate_of ? `#${row.duplicate_of}` : '—' }}</template></el-table-column>
        </el-table>
        <el-pagination v-model:current-page="page" :page-size="10" :total="total" layout="total, prev, pager, next" />
      </el-tab-pane>
      <el-tab-pane v-if="platform === 'baidu'" name="related-searches" label="相关搜索">
        <div class="media-toolbar">
          <CollectionKeywordFilter v-model="collectionKeyword" :platform="platform" @change="filterKeyword" />
          <el-input v-model="qInput" placeholder="搜索词或相关搜索" clearable class="media-query" @keyup.enter="filter" @clear="filter" />
          <el-button @click="filter">搜索</el-button>
          <el-tag v-if="taskFilter" closable @close="relatedTask(null)">任务 #{{ taskFilter }}</el-tag>
          <el-button :icon="Refresh" :disabled="busy" class="result-refresh" @click="reload">刷新</el-button>
        </div>
        <el-table :data="related" empty-text="暂无相关搜索">
          <el-table-column prop="keyword" label="搜索词" min-width="140" />
          <el-table-column prop="term" label="相关搜索" min-width="240" />
          <el-table-column label="模块" width="130"><template #default="{ row }">{{ (row.sections || [row.section]).map(key => ({related_search:'相关搜索',people_also_search:'大家还在搜'})[key]).join('、') }}</template></el-table-column>
          <el-table-column prop="seen_count" label="出现次数" width="88" />
          <el-table-column prop="task_count" label="涉及任务" width="88" />
          <el-table-column prop="url" label="搜索链接" min-width="220" show-overflow-tooltip />
          <el-table-column label="最近出现" width="140"><template #default="{ row }">{{ date(row.last_seen) }}</template></el-table-column>
        </el-table>
        <el-pagination v-model:current-page="relatedPage" :page-size="10" :total="relatedTotal" layout="total, prev, pager, next" />
      </el-tab-pane>
      <el-tab-pane name="tasks" label="任务">
        <el-table :data="tasks" row-key="id" empty-text="暂无任务">
          <el-table-column prop="id" label="编号" width="70" /><el-table-column prop="keyword" label="关键词" min-width="130" show-overflow-tooltip />
          <el-table-column label="状态" width="150"><template #default="{ row }">{{ row.cancel_requested && row.status === 'running' ? '正在暂停' : statusLabels[row.status] }}</template></el-table-column>
          <el-table-column prop="collected" label="相关条数" width="90" /><el-table-column prop="saved" label="新增" width="75" /><el-table-column prop="duplicates" label="重复" width="75" /><el-table-column prop="irrelevant" label="不相关" width="85" />
          <el-table-column label="进度 / 结束原因" min-width="240"><template #default="{ row }">{{ row.status === 'done' ? (reasons[row.reason] || row.reason) : row.message }}</template></el-table-column>
          <el-table-column label="开始时间" width="175"><template #default="{ row }">{{ date(row.started_at || row.created_at) }}</template></el-table-column>
          <el-table-column label="操作" :width="platform === 'baidu' ? 320 : 175" fixed="right"><template #default="{ row }">
            <el-button link type="primary" @click="filterTask(row.id)">结果</el-button>
            <el-button v-if="platform === 'baidu'" link type="primary" @click="relatedTask(row.id)">相关搜索</el-button>
            <el-button v-if="platform === 'baidu'" link type="primary" :loading="savingTask === row.id" :disabled="savingTask !== null || ['pending','running'].includes(row.status)" @click="saveTaskResults(row)">导出结果</el-button>
            <el-button v-if="['pending', 'running'].includes(row.status)" link :disabled="busy || !!row.cancel_requested" @click="pause(row)">暂停</el-button>
            <el-button v-else link :disabled="disabled" @click="rerun(row)">重跑</el-button>
          </template></el-table-column>
        </el-table>
        <el-pagination v-model:current-page="taskPage" :page-size="10" :total="taskTotal" layout="total, prev, pager, next" />
      </el-tab-pane>
      <el-tab-pane name="plans" label="采集计划">
        <el-button :disabled="!loaded" @click="editPlan()">新建计划</el-button>
        <el-table :data="plans" row-key="id" empty-text="暂无采集计划">
          <el-table-column prop="keyword" label="关键词" min-width="180" />
          <el-table-column label="定时采集" width="110"><template #default="{ row }">{{ row.enabled ? '开启' : '关闭' }}</template></el-table-column>
          <el-table-column label="间隔（分钟）" prop="interval_minutes" width="140" />
          <el-table-column label="下次运行" min-width="180"><template #default="{ row }">{{ row.enabled ? date(row.next_run) : '—' }}</template></el-table-column>
          <el-table-column label="操作" width="210"><template #default="{ row }">
            <el-button link type="primary" :disabled="disabled" @click="runPlan(row)">立即采集</el-button>
            <el-button link :disabled="busy" @click="editPlan(row)">编辑</el-button><el-button link type="danger" :disabled="busy" @click="removePlan(row)">删除</el-button>
          </template></el-table-column>
        </el-table>
      </el-tab-pane>
    </el-tabs>
    <OpinionBackfillDialog :controller="opinion" />
    <el-dialog v-model="planOpen" :title="planId ? '编辑采集计划' : '新建采集计划'" width="min(780px, 92vw)" :close-on-click-modal="false" :close-on-press-escape="!planSaving" :show-close="!planSaving">
      <el-form label-position="top" @submit.prevent="savePlan">
        <el-form-item label="关键词"><el-input v-model="plan.keyword" maxlength="100" /></el-form-item>
        <el-form-item label="软件运行时定时采集"><el-switch v-model="plan.enabled" /></el-form-item>
        <el-form-item v-if="plan.enabled" label="采集间隔（分钟）"><el-input-number v-model="plan.interval_minutes" :min="30" :max="10080" /></el-form-item>
        <MediaSearchOptions v-if="plan.options" :platform="platform" :options="plan.options" />
      </el-form>
      <template #footer><el-button :disabled="planSaving" @click="planOpen = false">取消</el-button><el-button type="primary" :loading="planSaving" @click="savePlan">保存计划</el-button></template>
    </el-dialog>
    <el-drawer v-model="detailOpen" title="采集内容" size="min(760px, 92vw)" @closed="!detailOpen && (detail = null)">
      <template v-if="detail">
        <el-descriptions :column="1" border>
          <el-descriptions-item :label="platform === 'baidu' ? '来源' : '作者'">{{ detail.author || '—' }}</el-descriptions-item>
          <el-descriptions-item v-if="platform !== 'baidu' && detail.published_at" label="发布时间">{{ date(detail.published_at) }}</el-descriptions-item>
          <el-descriptions-item label="采集时间">{{ date(detail.crawled_at) }}</el-descriptions-item>
          <el-descriptions-item v-if="contentScopes[detail.data?.content_scope]" label="内容范围">{{ contentScopes[detail.data.content_scope] }}</el-descriptions-item>
          <el-descriptions-item label="原始链接"><span class="media-url">{{ detail.source_url }}</span><el-button link type="primary" :disabled="busy" @click="openOriginal">打开原文</el-button></el-descriptions-item>
          <el-descriptions-item v-if="detail.data.comments != null" label="评论 / 点赞 / 转发">{{ detail.data.comments || 0 }} / {{ detail.data.attitudes || 0 }} / {{ detail.data.reposts || 0 }}</el-descriptions-item>
        </el-descriptions>
        <h3 v-if="detail.title">{{ detail.title }}</h3>
        <p class="media-body">{{ detail.content }}</p>
        <OpinionAnalysisDetail :record="detail" :task-id="taskFilter" @change="reload" />
        <el-alert v-if="['toutiao', 'baidu'].includes(platform)" title="此处保存搜索页标题与摘要；完整原文通过原始链接查看。" type="info" :closable="false" />
      </template>
    </el-drawer>
  </div>
</template>

<style scoped>
.media-workspace { max-width: 1600px; }
.media-controls { margin-bottom: var(--s-4); }
.media-toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; margin-bottom: 20px; }
.result-refresh { margin-left: auto; }
.media-heading { margin-bottom: var(--s-4); }
.heading-spacer { flex: 1; }
.platform-page-trigger { display: grid; place-items: center; width: 40px; height: 40px; padding: 0; border: 0; border-radius: var(--r-sm); background: transparent; cursor: pointer; }
.platform-page-trigger:hover:not(:disabled) { background: var(--c-bg-inset); }
.platform-page-trigger:disabled { opacity: .5; cursor: not-allowed; }
.media-search { margin-top: var(--s-4); }
.media-results { min-width: 0; }
.media-query { width: 250px; }
.media-select { width: 130px; }
.media-excerpt { display: block; width: 100%; overflow: hidden; text-overflow: ellipsis; text-align: left; }
.media-body { white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.8; margin-top: 24px; user-select: text; }
.media-url { overflow-wrap: anywhere; user-select: text; }
.el-pagination { margin-top: 20px; justify-content: flex-end; }
.el-alert { margin-bottom: 16px; }
</style>
