<script setup>
import { computed, ref, watch, nextTick } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Refresh } from '@element-plus/icons-vue'
import api from '../api'
import { useMediaData } from '../composables/useMediaData'
import SavedPostImages from '../components/SavedPostImages.vue'
import CollectionKeywordFilter from '../components/CollectionKeywordFilter.vue'
import RecognitionFilter from '../components/RecognitionFilter.vue'
import OpinionJudgement from '../components/OpinionJudgement.vue'
import OpinionAnalysisDetail from '../components/OpinionAnalysisDetail.vue'
import { useOpinionAnalysis } from '../composables/useOpinionAnalysis'
import OpinionBackfillDialog from '../components/OpinionBackfillDialog.vue'

const route = useRoute(), router = useRouter()
const dataTable = ref(null)
const platform = computed(() => route.path.split('/').filter(Boolean).at(-1))
const hasPublishedAt = computed(() => platform.value !== 'baidu')
const taskId = computed(() => /^\d+$/.test(String(route.query.task_id || '')) && Number.isSafeInteger(Number(route.query.task_id))
  && Number(route.query.task_id) > 0 ? Number(route.query.task_id) : null)
const { state, reload, filter, changePage, changeSize, changeFilters, showDetail, loadOccurrences,
  showRelatedDetail, loadRelatedOccurrences, changeRelatedSize, openOriginal } = useMediaData(platform, api, taskId)
const opinion = useOpinionAnalysis(api, () => ({ platform: platform.value,
  task_id: taskId.value || undefined, keyword: state.keyword, q: state.query,
  ...(state.recognition !== 'all' ? { recognition: state.recognition } : {}) }))
const { state: opinionState, selectionKey } = opinion
const selection = opinion.bindSelection(dataTable, () => state.rows, () => state.view === 'posts')
const fillAnalyses = () => opinion.openBackfill()
watch(() => state.rows, async () => { await nextTick(); dataTable.value?.setScrollTop(0) }, { flush: 'post' })
const scopes = { full_post: '帖子全文', post_text: '帖子正文', search_excerpt: '搜索摘要',
  search_snippet: '搜索页标题与摘要', search_card: '搜索卡片文案' }
const regions = { right: '右侧', bottom: '底部', inline: '结果区' }
const sections = { related_search: '相关搜索', people_also_search: '大家还在搜' }
function excerpt(row) {
  const content = String(row.content || '').trim(), title = String(row.title || '').trim()
  if (content === title) return ''
  return title && content.startsWith(title + '\n') ? content.slice(title.length).trimStart() : content
}
function date(value) {
  if (!value) return '—'
  const result = new Date(typeof value === 'number' ? value * 1000 : value)
  return Number.isNaN(result.getTime()) ? '—' : result.toLocaleString('zh-CN', { hour12: false })
}
function clearTask() {
  const query = { ...route.query }; delete query.task_id
  return router.replace({ query })
}
async function open() {
  try { await openOriginal() } catch { /* API displays the error. */ }
}
</script>

<template>
  <div class="content-inner media-data">
    <el-form inline class="data-toolbar" @submit.prevent="filter">
    <el-form-item v-if="platform === 'baidu'">
    <el-radio-group v-model="state.view" size="small" aria-label="百度数据类型">
      <el-radio-button value="posts">采集结果</el-radio-button>
      <el-radio-button value="related-searches">相关搜索</el-radio-button>
    </el-radio-group>
    </el-form-item>
      <el-form-item><CollectionKeywordFilter v-model="state.keyword" :platform="platform" @change="changeFilters" /></el-form-item>
      <el-form-item v-if="state.view === 'posts'"><RecognitionFilter v-model="state.recognition" @change="changeFilters" /></el-form-item>
      <el-form-item class="query-field">
        <el-input v-model="state.input" maxlength="100" clearable class="query-input"
          :placeholder="state.view === 'related-searches' ? '搜索词或相关搜索' : '搜索内容或作者'"
          aria-label="搜索已保存的数据" @clear="filter" />
      </el-form-item>
      <el-form-item><el-button native-type="submit">搜索</el-button></el-form-item>
      <el-form-item v-if="taskId"><el-tag closable @close="clearTask">任务 #{{ taskId }}</el-tag></el-form-item>
      <el-form-item v-if="state.view === 'posts'"><el-button :loading="opinionState.busy" @click="fillAnalyses">补齐判定<template v-if="opinionState.selectedIds.length">（{{ opinionState.selectedIds.length }}）</template></el-button></el-form-item>
      <el-form-item class="refresh-control"><el-button :icon="Refresh" :loading="state.loading" @click="reload">刷新</el-button></el-form-item>
    </el-form>
    <el-alert v-if="state.error" :title="state.error" type="error" :closable="false" />
    <div class="data-table">
    <el-table v-if="state.view === 'posts'" :key="selectionKey" ref="dataTable" v-loading="state.loading" :data="state.rows" row-key="id" height="100%" style="width: 100%"
      empty-text="暂无已保存的采集数据" @row-dblclick="showDetail" @select="selection.onSelect" @select-all="selection.onSelect">
      <el-table-column type="selection" width="44" :selectable="opinion.canSelect" />
      <el-table-column label="内容" min-width="240">
        <template #default="{ row }">
          <el-button link type="primary" class="record-title" @click="showDetail(row)">{{ row.title || row.content }}</el-button>
          <p v-if="row.title && excerpt(row)" class="record-excerpt">{{ excerpt(row) }}</p>
          <SavedPostImages v-if="row.media?.length" compact :post-id="row.id" :task-id="taskId" :media="row.media" />
        </template>
      </el-table-column>
      <el-table-column prop="author" :label="platform === 'baidu' ? '来源' : '作者'" width="120" show-overflow-tooltip />
      <el-table-column label="AI判定" width="120"><template #default="{ row }"><OpinionJudgement :analysis="row.ai_analysis" @open="showDetail(row)" /></template></el-table-column>
      <el-table-column v-if="hasPublishedAt" label="发布时间" width="128"><template #default="{ row }"><span class="record-date">{{ date(row.published_at) }}</span></template></el-table-column>
      <el-table-column label="采集时间" width="128"><template #default="{ row }"><span class="record-date">{{ date(row.crawled_at) }}</span></template></el-table-column>
      <el-table-column v-if="platform === 'baidu'" label="命中次数" width="80" align="right"><template #default="{ row }">{{ row.dedup?.seen_count ?? '—' }}</template></el-table-column>
      <el-table-column v-if="platform === 'baidu'" label="相似记录" width="96"><template #default="{ row }">{{ row.possible_duplicate_of ? `疑似 #${row.possible_duplicate_of}` : '—' }}</template></el-table-column>
    </el-table>
    <el-table v-else ref="dataTable" v-loading="state.loading" :data="state.rows" height="100%" style="width: 100%" empty-text="暂无已保存的相关搜索">
      <el-table-column prop="keyword" label="搜索词" width="110" show-overflow-tooltip />
      <el-table-column label="相关搜索" min-width="200"><template #default="{ row }"><el-button link type="primary" class="record-title" @click="showRelatedDetail(row)">{{ row.term }}</el-button><span class="related-url selectable" :title="row.url">{{ row.url }}</span></template></el-table-column>
      <el-table-column label="模块" width="124"><template #default="{ row }">{{ (row.sections || [row.section]).map(key => sections[key]).join('、') }}</template></el-table-column>
      <el-table-column label="出现次数" width="88" align="right"><template #default="{ row }"><el-button link type="primary" @click="showRelatedDetail(row)">{{ row.seen_count }}</el-button></template></el-table-column>
      <el-table-column prop="task_count" label="涉及任务" width="88" align="right" />
      <el-table-column label="最近出现" width="128"><template #default="{ row }"><span class="record-date">{{ date(row.last_seen) }}</span></template></el-table-column>
    </el-table>
    </div>
    <OpinionBackfillDialog :controller="opinion" />
    <el-pagination :current-page="state.page" :page-size="state.pageSize" :page-sizes="[10, 20, 50, 100]"
      :total="state.total" :pager-count="5" layout="total, sizes, prev, pager, next" @current-change="changePage" @size-change="changeSize" />
    <el-drawer v-model="state.detailOpen" title="采集内容" size="min(760px, 92vw)">
      <div v-loading="state.detailLoading" class="record-detail">
        <template v-if="state.detail">
          <el-descriptions :column="1" border>
            <el-descriptions-item :label="platform === 'baidu' ? '来源' : '作者'">{{ state.detail.author || '—' }}</el-descriptions-item>
            <el-descriptions-item v-if="hasPublishedAt && state.detail.published_at" label="发布时间">{{ date(state.detail.published_at) }}</el-descriptions-item>
            <el-descriptions-item label="采集时间">{{ date(state.detail.crawled_at) }}</el-descriptions-item>
            <el-descriptions-item v-if="state.detail.data?.comments != null" label="评论 / 点赞 / 转发">{{ state.detail.data.comments || 0 }} / {{ state.detail.data.attitudes || 0 }} / {{ state.detail.data.reposts || 0 }}</el-descriptions-item>
            <el-descriptions-item v-if="scopes[state.detail.data?.content_scope]" label="内容范围">{{ scopes[state.detail.data.content_scope] }}</el-descriptions-item>
            <el-descriptions-item label="原始链接"><span class="selectable record-url">{{ state.detail.source_url }}</span><el-button v-if="state.detail.source_url" link type="primary" :loading="state.opening" @click="open">打开原文</el-button></el-descriptions-item>
            <template v-if="platform === 'baidu' && state.detail.dedup">
              <el-descriptions-item label="文章标识"><span class="selectable record-url">{{ state.detail.dedup.identity_key }}</span></el-descriptions-item>
              <el-descriptions-item label="命中次数">{{ state.detail.dedup.seen_count }}<el-button link type="primary" @click="loadOccurrences(1)">查看命中记录</el-button></el-descriptions-item>
              <el-descriptions-item label="首次发现">{{ date(state.detail.dedup.first_seen) }}</el-descriptions-item>
              <el-descriptions-item label="最近发现">{{ date(state.detail.dedup.last_seen) }}</el-descriptions-item>
            </template>
          </el-descriptions>
          <h3 v-if="state.detail.title" class="detail-title selectable">{{ state.detail.title }}</h3>
          <p class="record-body selectable">{{ state.detail.content }}</p>
          <OpinionAnalysisDetail :record="state.detail" :task-id="taskId" @change="reload" />
          <el-alert v-if="state.hitsError" :title="state.hitsError" type="error" :closable="false" />
          <template v-if="state.hitsLoaded || state.hitsLoading">
            <el-table :data="state.hits" v-loading="state.hitsLoading" row-key="id" empty-text="暂无命中记录">
              <el-table-column prop="keyword" label="关键词" min-width="100" />
              <el-table-column label="页码 / 位置" width="110"><template #default="{ row }">{{ row.page_offset >= 0 ? Math.floor(row.page_offset / 10) + 1 : '—' }} / {{ row.position ?? '—' }}</template></el-table-column>
              <el-table-column label="当时摘要" min-width="220"><template #default="{ row }"><span class="selectable">{{ row.legacy ? '历史记录（缺少当时快照）：' : '' }}{{ row.content }}</span></template></el-table-column>
              <el-table-column prop="source_url" label="当时链接" min-width="180" show-overflow-tooltip />
              <el-table-column label="时间" width="170"><template #default="{ row }">{{ date(row.captured_at) }}</template></el-table-column>
            </el-table>
            <el-pagination :current-page="state.hitsPage" :page-size="10" :total="state.hitsTotal" layout="total, prev, pager, next" @current-change="loadOccurrences" />
          </template>
        </template>
      </div>
    </el-drawer>
    <el-drawer v-model="state.relatedOpen" title="出现记录" size="min(860px, 94vw)" body-class="related-history-body">
      <div v-if="state.relatedDetail" class="related-history">
        <el-descriptions :column="2" border size="small">
          <el-descriptions-item label="搜索词">{{ state.relatedDetail.keyword }}</el-descriptions-item>
          <el-descriptions-item label="相关搜索"><span class="selectable">{{ state.relatedDetail.term }}</span></el-descriptions-item>
          <el-descriptions-item label="出现次数">{{ state.relatedDetail.seen_count }}</el-descriptions-item>
          <el-descriptions-item label="首次出现">{{ date(state.relatedDetail.first_seen) }}</el-descriptions-item>
          <el-descriptions-item label="最近出现">{{ date(state.relatedDetail.last_seen) }}</el-descriptions-item>
        </el-descriptions>
        <el-alert v-if="state.hitsError" :title="state.hitsError" type="error" :closable="false" />
        <el-button v-if="state.hitsError" @click="loadRelatedOccurrences(state.hitsPage)">重试</el-button>
        <div class="related-history-table">
        <el-table :data="state.hits" v-loading="state.hitsLoading" height="100%" empty-text="暂无出现记录">
          <el-table-column prop="task_id" label="任务" width="72" />
          <el-table-column label="页码" width="64"><template #default="{ row }">{{ Math.floor(row.page_offset / 10) + 1 }}</template></el-table-column>
          <el-table-column label="模块" min-width="120"><template #default="{ row }">{{ sections[row.section] }}</template></el-table-column>
          <el-table-column label="位置" width="80"><template #default="{ row }">{{ regions[row.region] }}</template></el-table-column>
          <el-table-column prop="position" label="顺序" width="64" />
          <el-table-column label="采集时间" width="160"><template #default="{ row }">{{ date(row.captured_at) }}</template></el-table-column>
        </el-table>
        </div>
      </div>
      <template #footer>
        <el-pagination v-if="state.relatedDetail" class="related-history-pagination" :current-page="state.hitsPage"
          :page-size="state.relatedPageSize" :page-sizes="[10, 20, 50]" :total="state.hitsTotal" :pager-count="5"
          :disabled="state.hitsLoading" layout="total, sizes, prev, pager, next"
          @current-change="loadRelatedOccurrences" @size-change="changeRelatedSize" />
      </template>
    </el-drawer>
  </div>
</template>

<style scoped>
.media-data { display: flex; flex-direction: column; gap: var(--s-3); width: 100%; height: 100%; min-width: 0; min-height: 0; overflow: hidden; }
.data-toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: var(--s-2); flex-shrink: 0; }
.data-toolbar .el-form-item { margin: 0; }
.data-toolbar .refresh-control { margin-left: auto; }
.query-field { flex: 1 1 180px; max-width: 320px; min-width: 0; }
.query-input { width: 100%; }
.data-table { flex: 1 1 0; width: 100%; min-width: 0; min-height: 0; overflow: hidden; }
.record-title { display: block; width: 100%; max-width: 100%; height: auto; padding: 0; text-align: left; white-space: normal; }
.record-title :deep(span) { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.record-excerpt { margin-top: var(--s-1); color: var(--c-text-secondary); font-size: var(--t-sm); line-height: 1.55; display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; overflow-wrap: anywhere; }
.record-date { display: block; font-size: var(--t-sm); line-height: 1.5; font-variant-numeric: tabular-nums; white-space: normal; word-break: normal; }
.related-url { display: block; margin-top: var(--s-1); font-size: var(--t-xs); color: var(--c-text-tertiary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.el-pagination { flex-shrink: 0; justify-content: flex-end; flex-wrap: wrap; gap: var(--s-2); }
.record-detail { min-height: 120px; }
.detail-title { font-size: var(--t-base); margin-top: var(--s-4); }
.record-body { white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.8; margin-top: var(--s-4); }
.record-url { overflow-wrap: anywhere; margin-right: var(--s-2); }
:global(.related-history-body) { display: flex; flex-direction: column; min-height: 0; overflow: hidden; }
.related-history { display: flex; flex-direction: column; flex: 1; gap: var(--s-3); min-width: 0; min-height: 0; }
.related-history > .el-descriptions, .related-history > .el-alert { flex-shrink: 0; }
.related-history-table { flex: 1; min-width: 0; min-height: 0; overflow: hidden; }
.related-history-pagination { justify-content: flex-end; }
@media (max-width: 1000px) {
  .media-data { padding: var(--s-3); }
  .data-toolbar { column-gap: var(--s-2); row-gap: var(--s-1); }
}
</style>
