<script setup>
import { onMounted } from 'vue'
import api from '../api'
import { useOpinionAnalysis } from '../composables/useOpinionAnalysis'
const { state, loadSettings, setAuto, setConcurrency } = useOpinionAnalysis(api)
onMounted(loadSettings)
</script>
<template>
  <section class="grp">
    <h3>舆情检测</h3>
    <div class="row"><div class="row-main"><span class="row-title">自动检测新采集内容</span></div><div class="row-ctl"><el-switch :model-value="state.settings.auto_enabled" inline-prompt active-text="启用" inactive-text="停用" :width="56" aria-label="自动舆情检测" :disabled="!state.loaded || state.busy || state.loading" @change="setAuto" /></div></div>
    <div class="row"><div class="row-main"><span class="row-title">判定并发数</span></div><div class="row-ctl"><el-input-number :model-value="state.settings.concurrency ?? 2" :min="1" :max="4" size="small" controls-position="right" aria-label="判定并发数" :disabled="!state.loaded || state.busy || state.loading" @change="setConcurrency" /></div></div>
    <el-alert v-if="state.error || state.settings.configuration_error" :title="state.error || state.settings.configuration_error" type="error" :closable="false" />
  </section>
</template>
