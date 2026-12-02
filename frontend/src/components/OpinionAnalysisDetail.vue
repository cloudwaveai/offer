<script setup>
import { computed, ref, watch } from 'vue'
import api from '../api'
import { useOpinionAnalysis } from '../composables/useOpinionAnalysis'
import { useLatestRequest } from '../composables/useLatestRequest'
import OpinionJudgement from './OpinionJudgement.vue'
const props = defineProps({ record: { type: Object, required: true }, taskId: Number })
const emit = defineEmits(['change'])
const override = ref(null), refreshing = ref(false)
const { state, analyse } = useOpinionAnalysis(api)
const request = useLatestRequest()
const analysis = computed(() => override.value || props.record.ai_analysis || { status: 'unanalysed' })
const result = computed(() => analysis.value.status === 'done' ? analysis.value.result : null)
const pending = computed(() => ['pending', 'running'].includes(analysis.value.status))
watch(() => [props.record, props.taskId], () => { override.value = null; void request(async () => null, () => {}) })
async function act() {
  const id = props.record.id, task = props.taskId
  if (pending.value) {
    refreshing.value = true
    try {
      await request(options => api.get(`/desktop/media/posts/${id}`, { ...options, params: task ? { task_id: task } : undefined }),
        row => { if (props.record.id === id && props.taskId === task) { override.value = row.ai_analysis; emit('change') } },
        () => { refreshing.value = false })
    } catch { /* The API shows request errors. */ }
    return
  }
  const value = await analyse(id, task)
  if (value && props.record.id === id && props.taskId === task) { override.value = value.ai_analysis; emit('change') }
}
</script>
<template>
  <section class="opinion-detail">
    <div class="opinion-heading"><div class="opinion-heading-main"><h3>AI判定</h3><OpinionJudgement :analysis="analysis" :interactive="false" /></div><el-button size="small" :loading="state.busy || refreshing" @click="act">{{ pending ? '刷新判定' : analysis.status === 'unanalysed' ? '开始判定' : '重新判定' }}</el-button></div>
    <el-alert v-if="analysis.error || state.error" :title="analysis.error || state.error" type="error" :closable="false" />
    <template v-if="result">
      <p v-if="analysis.input_changed" class="analysis-meta">内容或图片已变更，当前显示此前判定。</p>
      <p class="opinion-conclusion selectable">{{ result.summary }}</p>
      <div class="analysis-meta"><span>{{ ({ insurance: '保险相关', unrelated: '与保险无关', uncertain: '相关性待核实' })[result.relevance] }}</span><span>判断把握：{{ ({ low: '低', medium: '中', high: '高' })[result.confidence] }}</span><span v-if="result.needs_review">需人工复核</span></div>
      <div><h4>判定依据</h4><p class="selectable">{{ result.reason }}</p></div>
      <div v-if="result.evidence.length"><h4>原文证据</h4><blockquote v-for="quote in result.evidence" :key="quote" class="selectable">{{ quote }}</blockquote></div>
      <div v-if="result.image_evidence?.length"><h4>图片证据</h4><blockquote v-for="item in result.image_evidence" :key="item.asset_id" class="selectable">图片 {{ (analysis.model?.image_assets || []).indexOf(item.asset_id) + 1 }}：{{ item.description }}</blockquote></div>
      <div v-if="result.actions.length"><h4>核实与处理建议</h4><ul><li v-for="action in result.actions" :key="action">{{ action }}</li></ul></div>
      <div class="analysis-meta"><span>{{ analysis.model?.model }}</span><span>{{ analysis.analysed_at ? new Date(analysis.analysed_at * 1000).toLocaleString('zh-CN', { hour12: false }) : '' }}</span></div>
      <div v-if="analysis.model?.image_assets?.length || analysis.model?.missing_images" class="analysis-meta"><span>已分析图片 {{ analysis.model.image_assets?.length || 0 }} 张</span><span v-if="analysis.model.missing_images">不可用 {{ analysis.model.missing_images }} 张</span></div>
    </template>
  </section>
</template>
<style scoped>
.opinion-detail { margin-top: var(--s-4); padding-top: var(--s-3); border-top: 1px solid var(--c-border); display: grid; gap: var(--s-2); }
.opinion-heading { display: flex; align-items: center; justify-content: space-between; gap: var(--s-2); }
.opinion-heading-main { display: flex; align-items: center; flex-wrap: wrap; gap: var(--s-3); min-width: 0; }
.opinion-heading h3, .opinion-detail h4 { margin: 0; font-size: var(--t-sm); }
.opinion-detail h4 { margin-bottom: var(--s-1); color: var(--c-text-secondary); font-weight: 500; }
.opinion-detail p, .opinion-detail ul { margin: 0; line-height: 1.7; overflow-wrap: anywhere; }
blockquote { margin: var(--s-1) 0; padding-left: var(--s-2); border-left: 2px solid var(--c-border); white-space: pre-wrap; }
.analysis-meta { display: flex; flex-wrap: wrap; gap: var(--s-1) var(--s-3); color: var(--c-text-tertiary); font-size: var(--t-xs); }
</style>
