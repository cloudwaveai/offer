<script setup>
import { computed } from 'vue'
import { ElButton, ElText } from 'element-plus'
const props = defineProps({ analysis: Object, interactive: { type: Boolean, default: true } })
defineEmits(['open'])
const labels = { unanalysed: '未分析', pending: '待分析', running: '分析中', failed: '分析失败' }
const risk = { none: '未发现负面', low: '低风险', medium: '中风险', high: '高风险' }
const result = computed(() => props.analysis?.status === 'done' ? props.analysis.result : null)
const label = computed(() => !result.value ? labels[props.analysis?.status] || '未分析'
  : result.value.relevance === 'uncertain' || result.value.tone === 'uncertain' ? '信息不足'
    : result.value.relevance === 'unrelated' ? '与保险无关' : risk[result.value.risk_level])
const type = computed(() => props.analysis?.status === 'failed' || ['low', 'medium', 'high'].includes(result.value?.risk_level) ? 'danger'
  : label.value === '信息不足' ? 'warning' : 'info')
</script>
<template>
  <component :is="interactive ? ElButton : ElText" v-bind="interactive ? { link: true } : {}" :type="type" class="opinion-result" @click="interactive && $emit('open')">{{ label }}</component>
</template>
<style scoped>
.opinion-result { width: fit-content; max-width: 100%; height: auto; padding: 0; white-space: nowrap; font-size: var(--t-sm); line-height: 1.5; }
</style>
