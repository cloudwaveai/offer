<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import api from '../api'
import AiPrompts from '../components/AiPrompts.vue'
import AiModels from '../components/AiModels.vue'
import OpinionAnalysisSettings from '../components/OpinionAnalysisSettings.vue'

const route = useRoute()
const router = useRouter()
const scroller = ref(null)
const loading = ref(true)
const loaded = ref(false)
const aiAccess = ref({ enabled: false, task_control: false, running: false })
const accessSaving = ref(false)
const sections = [{ key: 'ai', label: 'AI' }, { key: 'prompts', label: '提示词' }, { key: 'opinion', label: '舆情检测' }, { key: 'access', label: '运维查询' }]
const active = computed({
  get: () => sections.some(section => section.key === route.query.tab) ? route.query.tab : 'ai',
  set: tab => router.replace({ query: { ...route.query, tab } }),
})
function go(tab) {
  if (active.value === tab) return
  if (scroller.value) scroller.value.scrollTop = 0
  active.value = tab
}
async function load() {
  loading.value = true
  try {
    aiAccess.value = await api.get('/desktop/ai-access')
    loaded.value = true
  } finally { loading.value = false }
}
async function setAccess(enabled, taskControl) {
  if (accessSaving.value || !loaded.value) return
  accessSaving.value = true
  try { aiAccess.value = await api.put('/desktop/ai-access', { enabled, task_control: enabled && taskControl }) }
  finally { accessSaving.value = false }
}
onMounted(load)
</script>

<template>
  <div ref="scroller" class="set">
    <div class="set-inner">
      <div class="set-head"><div class="set-head-text"><p class="set-label">设置</p></div></div>
      <nav class="set-nav" aria-label="设置分类">
        <button v-for="item in sections" :key="item.key" type="button" class="nav-i"
          :class="{ on: active === item.key }" :aria-current="active === item.key ? 'page' : undefined"
          @click="go(item.key)">{{ item.label }}</button>
      </nav>
      <div class="set-pane" v-loading="loading">
        <section v-if="active === 'access'" class="grp">
          <h3>运维权限</h3>
          <div class="row">
            <div class="row-main"><span class="row-title">允许运维查询</span></div>
            <div class="row-ctl"><el-switch :model-value="aiAccess.enabled" :disabled="!loaded || accessSaving"
              @change="value => setAccess(value, value && aiAccess.task_control)" /></div>
          </div>
          <div class="row">
            <div class="row-main"><span class="row-title">允许运维操作</span></div>
            <div class="row-ctl"><el-switch :model-value="aiAccess.task_control" :disabled="!loaded || accessSaving || !aiAccess.enabled"
              @change="value => setAccess(aiAccess.enabled, value)" /></div>
          </div>
          <el-alert v-if="aiAccess.error" :title="aiAccess.error" type="error" :closable="false" />
        </section>
        <AiPrompts v-else-if="active === 'prompts'" />
        <OpinionAnalysisSettings v-else-if="active === 'opinion'" />
        <AiModels v-else />
      </div>
    </div>
  </div>
</template>

<style scoped src="../styles/settings-layout.css"></style>
<style src="../styles/settings-panels.css"></style>
